"""The API's side of the work: enqueue a job, record a decision, read a row.

It holds a DBOS *client*, which only reads and writes rows in Postgres. It
never runs workflow code, so a process holding it can never take a job off a
queue by accident.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from dbos import DBOSClient
from opentelemetry import context as otel_context

from . import conversations, db, jobs, signals, telecom
from .config import Settings
from .context import summaries
from .ids import child_id, new_id
from .payments import states
from .runtime import PAYMENTS_QUEUE, SERIALIZER, TURNS_QUEUE


class Refused(Exception):
    """A request the caller may not make right now, with the HTTP status to answer with."""

    def __init__(self, http_status: int, error: str, **detail: Any) -> None:
        super().__init__(error)
        self.http_status, self.error, self.detail = http_status, error, detail


class Control:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.dbos = DBOSClient(system_database_url=settings.database_url, serializer=SERIALIZER)

    def close(self) -> None:
        self.dbos.destroy()

    async def result(self, workflow_id: str) -> Any:
        """Wait for a workflow to end and return what it returned."""
        handle = await self.dbos.retrieve_workflow_async(workflow_id)
        return await handle.get_result()

    # ---------------------------------------------------------------- conversations

    async def create_conversation(self) -> dict[str, Any]:
        conversation_id = new_id()
        await conversations.create(conversation_id)
        return await self.conversation(conversation_id)

    async def conversation(self, conversation_id: str) -> dict[str, Any] | None:
        """A conversation, its turns, the payment request waiting on the customer, if any, and what the model is sent shortened."""
        row = await conversations.get(conversation_id)
        if row is None:
            return None
        waiting = await states.open_request(row["customer_id"]) if row["customer_id"] else None
        turns = await conversations.turns(conversation_id)
        return {
            "conversation_id": str(row["conversation_id"]),
            "customer_id": row["customer_id"],
            "created_at": row["created_at"].isoformat(),
            "turns": [conversations.public_turn(turn) for turn in turns],
            "open_payment_request": states.public(waiting) if waiting else None,
            "handoffs": [
                {"handoff_id": str(h["handoff_id"]), "reason": h["reason"], "at": h["created_at"].isoformat()}
                for h in await conversations.handoffs(conversation_id)
            ],
            # Each time the conversation was found over a size limit: the tool results sent as markers since, and
            # each summary of its older turns that was written or could not be.
            "context_decisions": await summaries.view(conversation_id),
            "summary_job": await self.summary_job([str(turn["turn_id"]) for turn in turns]),
        }

    async def summary_job(self, turn_ids: list[str]) -> dict[str, Any] | None:
        """The conversation's summary job that has not ended, if there is one.

        A job that has ended left a decision. One that has not is on record
        only in DBOS, under an ID worked out from the turn whose end asked
        for it. A conversation has at most one.
        """
        asked = {summaries.decision_id(turn_id): turn_id for turn_id in turn_ids}
        if not asked:
            return None
        waiting = await self.dbos.list_workflows_async(workflow_ids=list(asked), status=["ENQUEUED", "PENDING"], load_input=False, load_output=False)
        if not waiting:
            return None
        job = waiting[-1]
        return {
            "job_id": job.workflow_id, "turn_id": asked[job.workflow_id], "status": "queued" if job.status == "ENQUEUED" else "running",
            "asked_at": datetime.fromtimestamp((job.created_at or 0) / 1000, timezone.utc).isoformat(),
        }  # fmt: skip

    async def turn(self, turn_id: str) -> dict[str, Any] | None:
        row = await conversations.turn(turn_id)
        return conversations.public_turn(row) if row else None

    async def post_message(self, conversation_id: str, *, text: str, idempotency_key: str) -> tuple[dict[str, Any], bool]:
        """Record the customer's message as a turn and put its job on the queue. Returns the turn and whether it is new.

        The one way a turn starts. Posting the same key again returns the same
        turn. If this process dies between the two writes the turn stays
        ``queued``; posting the same key again enqueues it. The job's ID is the
        turn's ID, so enqueuing twice starts one workflow.
        """

        if await conversations.get(conversation_id) is None:
            raise Refused(404, "not_found")
        turn, created = await conversations.create_turn(
            turn_id=new_id(), conversation_id=conversation_id, origin="customer", idempotency_key=idempotency_key, text=text
        )
        if not created and turn["request_hash"] != conversations.text_hash(text):
            raise Refused(422, "idempotency_key_reused", message="This Idempotency-Key was used for a different message.")
        turn_id = str(turn["turn_id"])
        if turn["status"] == "queued":
            await self.dbos.enqueue_async(
                {
                    "workflow_name": "agent_turn", "queue_name": TURNS_QUEUE, "workflow_id": turn_id,
                    # One turn at a time per conversation: the queue starts the next only when this one has ended.
                    "queue_partition_key": conversation_id,
                    # The caller's trace, saved with the job so the worker's spans join it.
                    "otel_context": otel_context.get_current(),
                },
                jobs.agent_turn(conversation_id=conversation_id, turn_id=turn_id, text=text, origin="customer"),
            )  # fmt: skip
        return conversations.public_turn(turn), created

    async def cancel_turn(self, turn_id: str) -> dict[str, Any]:
        """Ask a turn to stop. The one way to cancel: a timestamp on the turn's row, then a signal to the workers.

        The row is the request. The signal makes the worker running the turn
        act on it at once; without it the turn stops before its next model
        call. Asking twice changes nothing.
        """
        turn = await conversations.request_cancel(turn_id)
        if turn is None:
            raise Refused(404, "not_found")
        if turn["status"] in conversations.ENDED:
            raise Refused(409, "already_ended", status=turn["status"])
        await signals.send(signals.cancel_turn(turn_id=turn_id, conversation_id=str(turn["conversation_id"])))
        return conversations.public_turn(turn)

    # ---------------------------------------------------------------- payments

    async def request_payment(
        self, *, customer_id: str, bill_id: str, conversation_id: str | None = None, request_id: str | None = None,
        ttl_seconds: float | None = None,
    ) -> str:  # fmt: skip
        """Put a ``request_payment`` job on the queue. The request ID is also the workflow's ID."""
        request_id = request_id or new_id()
        job = jobs.request_payment(
            request_id=request_id, customer_id=customer_id, bill_id=bill_id, conversation_id=conversation_id,
            ttl_seconds=ttl_seconds if ttl_seconds is not None else self.settings.payment_request_ttl_seconds,
        )  # fmt: skip
        await self.dbos.enqueue_async(
            {"workflow_name": "request_payment", "queue_name": PAYMENTS_QUEUE, "workflow_id": request_id}, job
        )
        return request_id

    async def payment_request(self, request_id: str) -> dict[str, Any] | None:
        """A request, the bill's status, the customer's payment methods and the request's whole history."""
        request = await states.get(request_id)
        if request is None:
            return None
        bill = await telecom.bill(request["bill_id"])
        return {
            **states.public(request),
            "bill_status": bill["status"] if bill else None,
            "payment_methods": await telecom.payment_methods(request["customer_id"]),
            "history": [{**row, "at": row["at"].isoformat()} for row in await states.history(request_id)],
        }

    async def _decide(
        self, request_id: str, decision: str, amount_cents: int, payment_method_id: str | None,
        conversation_id: str | None = None,
    ) -> None:  # fmt: skip
        async with db.transaction() as conn:
            request = await db.fetch_one(
                conn,
                "SELECT *, expires_at <= now() AS overdue FROM support.payment_requests WHERE request_id = %s FOR UPDATE",
                (request_id,),
            )
            if request is None:
                raise Refused(404, "not_found")
            # The customer approves an amount they were shown. If it is not this request's amount, something is wrong.
            if amount_cents != request["amount_cents"]:
                raise Refused(409, "amount_mismatch", amount_cents=request["amount_cents"])
            status = request["status"]
            if status == "awaiting_approval" and conversation_id and conversation_id != str(request["conversation_id"]):
                # The customer came back in a later conversation. The outcome is reported where they are now,
                # but only if that conversation was identified as the same customer.
                if await conversations.customer_of(conversation_id) != request["customer_id"]:
                    raise Refused(403, "conversation_is_not_this_customer")
                await conn.execute(
                    "UPDATE support.payment_requests SET conversation_id = %s WHERE request_id = %s", (conversation_id, request_id)
                )

            if decision == "decline":
                if status == "declined":
                    return  # said twice: harmless
                if status != "awaiting_approval":
                    raise Refused(409, "not_awaiting_approval", status=status)
                await states.move(request_id, "awaiting_approval", "declined", actor="customer", conn=conn)
                return

            if status in ("approved", "charging", "paid"):
                return  # said twice: harmless
            if status != "awaiting_approval":
                raise Refused(409, "not_awaiting_approval", status=status)
            if request["overdue"]:
                # The sweep has not closed it yet, but its time is up.
                raise Refused(409, "expired")
            usable = {m["payment_method_id"] for m in await telecom.payment_methods(request["customer_id"]) if m["usable"]}
            if payment_method_id not in usable:
                raise Refused(422, "payment_method_not_usable", usable=sorted(usable))
            await states.move(
                request_id, "awaiting_approval", "approved", actor="customer", conn=conn, payment_method_id=payment_method_id
            )

    async def decide(
        self, request_id: str, *, decision: str, amount_cents: int, payment_method_id: str | None = None,
        conversation_id: str | None = None,
    ) -> dict[str, Any]:  # fmt: skip
        """Record the customer's approve or decline, then enqueue the job that acts on it.

        The decision is one conditional update, so approving twice, or
        approving and declining at once, changes the request only once. The
        job's ID is derived from the request ID, so enqueuing it twice starts
        one workflow. If this process dies between the two writes, the sweep
        finds the approved request and starts the job.
        """
        await self._decide(request_id, decision, amount_cents, payment_method_id, conversation_id)
        await self.dbos.enqueue_async(
            {
                "workflow_name": "settle_payment", "queue_name": PAYMENTS_QUEUE, "workflow_id": child_id(request_id, "settle"),
                "otel_context": otel_context.get_current(),  # the charge joins the trace of the request that approved it
            },
            request_id,
        )  # fmt: skip
        return await self.payment_request(request_id)

    async def resolve(self, request_id: str, *, outcome: str, note: str) -> dict[str, Any]:
        """A person closes a request parked as ``needs_attention``: it was paid, or it failed."""
        if outcome not in ("paid", "failed"):
            raise Refused(422, "outcome_must_be_paid_or_failed")
        moved = await states.move(request_id, "needs_attention", outcome, actor="operator", detail={"note": note})
        if not moved:
            raise Refused(409, "not_needs_attention")
        # The customer was told the payment could not be confirmed. Now that it is settled, tell them.
        await self.dbos.enqueue_async(
            {"workflow_name": "report_payment_outcome", "queue_name": PAYMENTS_QUEUE, "workflow_id": child_id(request_id, f"report:{outcome}")},
            request_id,
        )  # fmt: skip
        return await self.payment_request(request_id)

    async def sweep(self) -> str:
        """Run the sweep now instead of waiting for its schedule. For tests and demos."""
        workflow_id = new_id()
        await self.dbos.enqueue_async(
            {"workflow_name": "sweep_payment_requests", "queue_name": PAYMENTS_QUEUE, "workflow_id": workflow_id}, None, None
        )
        return workflow_id
