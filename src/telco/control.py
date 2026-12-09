"""The API's side of the work: enqueue a job, record a decision, read a row.

It holds a DBOS *client*, which only reads and writes rows in Postgres. It
never runs workflow code, so a process holding it can never take a job off a
queue by accident.
"""

from __future__ import annotations

import asyncio
from typing import Any

from dbos import DBOSClient

from . import db, telecom
from .config import Settings
from .ids import child_id, new_id
from .payments import states
from .runtime import PAYMENTS_QUEUE, SERIALIZER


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

    # ---------------------------------------------------------------- payments

    async def request_payment(
        self, *, customer_id: str, bill_id: str, conversation_id: str | None = None, request_id: str | None = None,
        ttl_seconds: float | None = None,
    ) -> str:  # fmt: skip
        """Put a ``request_payment`` job on the queue. The request ID is also the workflow's ID."""
        request_id = request_id or new_id()
        job = {
            "request_id": request_id,
            "customer_id": customer_id,
            "bill_id": bill_id,
            "conversation_id": conversation_id,
            # Saved with the job, so a later config change cannot move a deadline already promised.
            "ttl_seconds": ttl_seconds if ttl_seconds is not None else self.settings.payment_request_ttl_seconds,
        }
        await self.dbos.enqueue_async(
            {"workflow_name": "request_payment", "queue_name": PAYMENTS_QUEUE, "workflow_id": request_id}, job
        )
        return request_id

    def payment_request(self, request_id: str) -> dict[str, Any] | None:
        """A request, the bill's status, the customer's payment methods and the request's whole history."""
        request = states.get(request_id)
        if request is None:
            return None
        bill = telecom.bill(request["bill_id"])
        return {
            **states.public(request),
            "bill_status": bill["status"] if bill else None,
            "payment_methods": telecom.payment_methods(request["customer_id"]),
            "history": [{**row, "at": row["at"].isoformat()} for row in states.history(request_id)],
        }

    def _decide(self, request_id: str, decision: str, amount_cents: int, payment_method_id: str | None) -> None:
        with db.transaction() as conn:
            request = conn.execute(
                "SELECT *, expires_at <= now() AS overdue FROM support.payment_requests WHERE request_id = %s FOR UPDATE",
                (request_id,),
            ).fetchone()
            if request is None:
                raise Refused(404, "not_found")
            # The customer approves an amount they were shown. If it is not this request's amount, something is wrong.
            if amount_cents != request["amount_cents"]:
                raise Refused(409, "amount_mismatch", amount_cents=request["amount_cents"])
            status = request["status"]

            if decision == "decline":
                if status == "declined":
                    return  # said twice: harmless
                if status != "awaiting_approval":
                    raise Refused(409, "not_awaiting_approval", status=status)
                states.move(request_id, "awaiting_approval", "declined", actor="customer", conn=conn)
                return

            if status in ("approved", "charging", "paid"):
                return  # said twice: harmless
            if status != "awaiting_approval":
                raise Refused(409, "not_awaiting_approval", status=status)
            if request["overdue"]:
                # The sweep has not closed it yet, but its time is up.
                raise Refused(409, "expired")
            usable = {m["payment_method_id"] for m in telecom.payment_methods(request["customer_id"]) if m["usable"]}
            if payment_method_id not in usable:
                raise Refused(422, "payment_method_not_usable", usable=sorted(usable))
            states.move(
                request_id, "awaiting_approval", "approved", actor="customer", conn=conn, payment_method_id=payment_method_id
            )

    async def decide(
        self, request_id: str, *, decision: str, amount_cents: int, payment_method_id: str | None = None
    ) -> dict[str, Any]:
        """Record the customer's approve or decline, then enqueue the job that acts on it.

        The decision is one conditional update, so approving twice, or
        approving and declining at once, changes the request only once. The
        job's ID is derived from the request ID, so enqueuing it twice starts
        one workflow. If this process dies between the two writes, the sweep
        finds the approved request and starts the job.
        """
        await asyncio.to_thread(self._decide, request_id, decision, amount_cents, payment_method_id)
        await self.dbos.enqueue_async(
            {"workflow_name": "settle_payment", "queue_name": PAYMENTS_QUEUE, "workflow_id": child_id(request_id, "settle")},
            request_id,
        )
        return await asyncio.to_thread(self.payment_request, request_id)

    async def resolve(self, request_id: str, *, outcome: str, note: str) -> dict[str, Any]:
        """A person closes a request parked as ``needs_attention``: it was paid, or it failed."""
        if outcome not in ("paid", "failed"):
            raise Refused(422, "outcome_must_be_paid_or_failed")
        moved = await asyncio.to_thread(
            states.move, request_id, "needs_attention", outcome, actor="operator", detail={"note": note}
        )
        if not moved:
            raise Refused(409, "not_needs_attention")
        return await asyncio.to_thread(self.payment_request, request_id)

    async def sweep(self) -> str:
        """Run the sweep now instead of waiting for its schedule. For tests and demos."""
        workflow_id = new_id()
        await self.dbos.enqueue_async(
            {"workflow_name": "sweep_payment_requests", "queue_name": PAYMENTS_QUEUE, "workflow_id": workflow_id}, None, None
        )
        return workflow_id
