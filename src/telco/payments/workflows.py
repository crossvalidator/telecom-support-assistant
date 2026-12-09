"""The payment workflows. The order of steps is fixed here, in code.

Nothing outside this file, and no model, decides when money moves.

    request_payment   check the bill, open a request, bill -> Awaiting Payment.     Ends.
                      (the customer approves or declines; see control.py)
    settle_payment    charge the provider once, bill -> Paid, read the bill back,
                      then give the agent a turn to tell the customer.               Ends.
    sweep             close requests nobody answered; pick up approvals left stranded.

While a request waits for the customer nothing is running. The wait is a row
in ``support.payment_requests``.

When the charge step gives up without an answer, we do not guess. We ask the
provider "did my charge land?" with the same idempotency key, and act on what
it says: found -> carry on; never seen -> try again later with the same key;
could not ask -> park the request as ``needs_attention`` and change nothing.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Awaitable, Callable

from dbos import DBOS, SetEnqueueOptions, SetWorkflowID

from .. import conversations, db, events, jobs, telecom
from ..agent import statements
from ..config import settings
from ..ids import child_id, step_key
from ..observability import logs
from ..runtime import TURNS_QUEUE
from . import provider, states

log = logging.getLogger("telco.payments")

Step = Callable[..., Awaitable[dict[str, Any]]]


# ---------------------------------------------------------------- helpers


def provider_step(name: str) -> Callable[[Step], Step]:
    """Turn a function that calls the provider into a DBOS step.

    DBOS saves the returned value in Postgres. If the function raises
    ``InfraError`` it is retried with a growing pause; any other error is not.
    """

    def decorate(fn: Step) -> Step:
        @DBOS.step(
            name=name,
            retries_allowed=True,
            max_attempts=settings.step_max_attempts,
            interval_seconds=settings.step_retry_interval_seconds,
            backoff_rate=settings.step_backoff_rate,
            should_retry=lambda error: isinstance(error, provider.InfraError),
        )
        @functools.wraps(fn)
        async def step(*args: Any) -> dict[str, Any]:
            with logs.bind(step=name, attempt=events.current_attempt()):
                try:
                    result = await fn(*args)
                except Exception as error:
                    log.warning("step attempt failed", extra={"error": str(error)})
                    raise
                log.info("step finished", extra={"outcome": result.get("outcome")})
                return result

        return step

    return decorate


@dataclass
class Answer:
    """What a step call came to: a value, or no answer at all."""

    value: dict[str, Any] | None

    @property
    def unknown(self) -> bool:
        return self.value is None

    @property
    def outcome(self) -> str | None:
        return None if self.value is None else self.value.get("outcome")


async def ask(step: Step, *args: Any) -> Answer:
    """Run a step. If it gave up (retries ran out, or an error that is not retried),
    return an ``Answer`` marked unknown instead of raising.

    "Unknown" is the honest word: the call may have gone through. The workflow
    decides what to check next.
    """
    try:
        return Answer(await step(*args))
    except Exception as error:
        log.error("step gave up", extra={"step": getattr(step, "__name__", "?"), "error": f"{type(error).__name__}: {error}"})
        return Answer(None)


@DBOS.step(name="emit", retries_allowed=True, max_attempts=3, interval_seconds=0.2)
async def emit(conversation_id: str | None, type: str, data: dict[str, Any]) -> None:
    """Publish an event to the request's conversation. A step, so a re-run of the workflow skips it."""
    await events.from_step(conversation_id, type, data)


def summary(request: dict[str, Any]) -> dict[str, Any]:
    """What a payment workflow returns and publishes: the request, and the bill's status read back."""
    bill = telecom.bill(request["bill_id"])
    return {**states.public(request), "bill_status": bill["status"] if bill else None}


# The text of the turn the agent gets when a payment has ended. It carries no outcome: the agent
# reads that from the database with a tool, so nobody can fake a payment by typing these words.
OUTCOME = "The payment request for bill {bill_id} has ended. Read the outcome with get_payment_request and tell the user."

# What code itself tells the customer the moment their answer is recorded. No model is involved:
# these state a fact, and the agent is not woken while a payment is being processed.
ACCEPTED = ("The user accepted the payment request for bill {bill_id} in their app.",
            "I can see you accepted the payment request for bill {bill_id}. I'm processing the payment now.")  # fmt: skip
DECLINED = ("The user declined the payment request for bill {bill_id} in their app. Nothing was charged.",
            "I can see you declined the payment request for bill {bill_id}, so nothing was charged. What would you like to do instead?")  # fmt: skip


@DBOS.step(name="tell_customer", retries_allowed=True, max_attempts=3, interval_seconds=0.2)
async def tell_customer(request: dict[str, Any], answer: str) -> None:
    """Say, in the conversation, that the customer's answer was seen. Written by code, saved as a finished turn."""
    conversation_id = request["conversation_id"]
    if conversation_id is None:
        return
    happened, said = (text.format(bill_id=request["bill_id"]) for text in (ACCEPTED if answer == "accepted" else DECLINED))
    turn_id = child_id(request["request_id"], f"answer:{answer}")
    await asyncio.to_thread(
        statements.record, turn_id=turn_id, conversation_id=conversation_id,
        key=f"payment-answer:{request['request_id']}:{answer}", happened=happened, said=said,
    )  # fmt: skip
    await events.from_step(conversation_id, "assistant_message", {"turn_id": turn_id, "text": said})


@DBOS.step(name="open_outcome_turn")
async def open_outcome_turn(request: dict[str, Any]) -> dict[str, Any]:
    """Record the turn in which the agent reports a payment's outcome.

    Its ID comes from the request's ID and the outcome, so it is made once per
    outcome: a request parked for a person and later resolved is reported twice,
    once each.
    """
    request_id, status = request["request_id"], request["status"]
    job = jobs.agent_turn(
        conversation_id=request["conversation_id"], turn_id=child_id(request_id, f"outcome-turn:{status}"),
        text=statements.automated(OUTCOME.format(bill_id=request["bill_id"])), origin="system",
    )  # fmt: skip
    await asyncio.to_thread(
        conversations.create_turn, turn_id=job["turn_id"], conversation_id=job["conversation_id"], origin="system",
        idempotency_key=f"payment-outcome:{request_id}:{status}", text=job["text"],
    )  # fmt: skip
    return job


async def report(request: dict[str, Any]) -> None:
    """Publish a payment's outcome, and give the agent a turn to explain it to the customer.

    This is the only point at which a payment wakes the agent: when it has ended.
    """
    conversation_id = request["conversation_id"]
    await emit(conversation_id, "payment_result", request)
    if conversation_id is None:
        return
    from ..agent.turn import agent_turn  # imported here: the agent's tools import this module

    job = await open_outcome_turn(request)
    # The same queue as the customer's own messages, so this turn waits its place in the conversation.
    with SetWorkflowID(job["turn_id"]), SetEnqueueOptions(queue_partition_key=conversation_id):
        await DBOS.enqueue_workflow_async(TURNS_QUEUE, agent_turn, job)


# ---------------------------------------------------------------- request_payment


@DBOS.step(name="create_request")
async def create_request(request: dict[str, Any]) -> dict[str, Any]:
    outcome = await asyncio.to_thread(
        states.create,
        request_id=request["request_id"],
        customer_id=request["customer_id"],
        bill_id=request["bill_id"],
        conversation_id=request.get("conversation_id"),
        ttl_seconds=request["ttl_seconds"],
        workflow_id=DBOS.workflow_id,
    )
    if outcome["outcome"] == "created":
        outcome = {"outcome": "created", "request": await asyncio.to_thread(summary, outcome["request"])}
        outcome["payment_methods"] = await asyncio.to_thread(telecom.payment_methods, request["customer_id"])
    elif "open_request" in outcome:
        other = outcome["open_request"]
        outcome["open_request"] = {**other, "request_id": str(other["request_id"])}
    log.info("payment request", extra={"outcome": outcome["outcome"], "reason": outcome.get("reason")})
    return outcome


@DBOS.workflow(name="request_payment")
async def request_payment(request: dict[str, Any]) -> dict[str, Any]:
    """``request``: request_id, customer_id, bill_id, conversation_id, ttl_seconds.

    Returns ``{"outcome": "created", "request": ..., "payment_methods": [...]}`` or
    ``{"outcome": "refused", "reason": ...}``.
    """
    with logs.bind(payment_request_id=request["request_id"], workflow_id=DBOS.workflow_id, customer_id=request["customer_id"]):
        outcome = await create_request(request)
        if outcome["outcome"] == "created":
            await emit(request.get("conversation_id"), "payment_request", outcome)
        return outcome


# ---------------------------------------------------------------- settle_payment


@DBOS.step(name="load_request")
async def load_request(request_id: str) -> dict[str, Any]:
    request = await asyncio.to_thread(states.get, request_id)
    return {"outcome": "not_found"} if request is None else {"outcome": "found", **await asyncio.to_thread(summary, request)}


def _begin_charge(request_id: str, workflow_id: str | None) -> dict[str, Any]:
    with db.transaction() as conn:
        request = conn.execute(
            "SELECT * FROM support.payment_requests WHERE request_id = %s FOR UPDATE", (request_id,)
        ).fetchone()
        if request["status"] != "approved":
            return {"outcome": request["status"]}  # "charging" when this step is run a second time
        bill = conn.execute("SELECT * FROM telecom.bills WHERE bill_id = %s FOR UPDATE", (request["bill_id"],)).fetchone()
        if bill["status"] != "Awaiting Payment" or telecom.to_cents(bill["total_due"]) != request["amount_cents"]:
            states.move(request_id, "approved", "failed", actor="workflow", workflow_id=workflow_id, conn=conn, reason="bill_changed")
            return {"outcome": "bill_changed"}
        states.move(request_id, "approved", "charging", actor="workflow", workflow_id=workflow_id, conn=conn)
        return {"outcome": "charging"}


@DBOS.step(name="begin_charge")
async def begin_charge(request_id: str) -> dict[str, Any]:
    """The last check before money moves: the bill is still waiting for exactly this amount."""
    return await asyncio.to_thread(_begin_charge, request_id, DBOS.workflow_id)


@provider_step("charge")
async def charge(request_id: str, customer_id: str, payment_method_id: str, amount_cents: int, bill_id: str) -> dict[str, Any]:
    key = step_key(request_id, "charge")
    # The provider's own log is keyed by this value, so it is the way from our request to their record.
    log.info("calling the payment provider", extra={"idempotency_key": key, "amount_cents": amount_cents})
    reply = await provider.charge(
        key=key, customer_ref=customer_id, payment_method=payment_method_id, amount_cents=amount_cents, reference=bill_id,
    )  # fmt: skip
    return {"outcome": "charged", "charge_id": reply.body["charge_id"]} if reply.ok else {"outcome": "declined"}


@provider_step("find_charge")
async def find_charge(request_id: str) -> dict[str, Any]:
    """After charge gave no answer: did it land?"""
    reply = await provider.find_charge(step_key(request_id, "charge"))
    if not reply.ok:
        return {"outcome": "not_found"}
    if reply.body["status"] == "declined":
        return {"outcome": "declined"}
    return {"outcome": "charged", "charge_id": reply.body["charge_id"]}


def _finish(request_id: str, charged: dict[str, Any], workflow_id: str | None) -> dict[str, Any]:
    def go(new: str, **fields: Any) -> None:
        states.move(request_id, "charging", new, actor="workflow", workflow_id=workflow_id, conn=conn, **fields)

    with db.transaction() as conn:
        request = conn.execute(
            "SELECT * FROM support.payment_requests WHERE request_id = %s FOR UPDATE", (request_id,)
        ).fetchone()
        # If this step is being run a second time the request has already left "charging"; the moves below change nothing.
        if charged["outcome"] == "charged":
            bill = conn.execute("SELECT status FROM telecom.bills WHERE bill_id = %s FOR UPDATE", (request["bill_id"],)).fetchone()
            if bill["status"] == "Awaiting Payment":
                go("paid", provider_charge_id=charged["charge_id"])
            else:
                # Money was taken for a bill that can no longer be marked paid. A person decides; no automatic refund.
                go("needs_attention", provider_charge_id=charged["charge_id"], reason="charged_but_bill_not_awaiting_payment")
        elif charged["outcome"] == "declined":
            go("failed", reason="card_declined")
        elif charged["outcome"] == "not_charged":
            go("failed", reason="provider_unavailable")
        else:
            go("needs_attention", reason="charge_outcome_unknown")
    # Read back after the commit: what we report is what the database now says.
    return summary(states.get(request_id))


@DBOS.step(name="finish")
async def finish(request_id: str, charged: dict[str, Any]) -> dict[str, Any]:
    """Record the outcome and the bill's new status in one transaction, then read both back."""
    result = await asyncio.to_thread(_finish, request_id, charged, DBOS.workflow_id)
    log.info("payment settled", extra={"status": result["status"], "reason": result["reason"], "bill_status": result["bill_status"]})
    return result


async def _charge(request: dict[str, Any]) -> dict[str, Any]:
    """Charge once, or find out that we already did. Returns charged, declined, not_charged or unknown."""
    request_id, conversation_id = request["request_id"], request["conversation_id"]
    seen = "unknown"
    for attempt_round in range(1, settings.charge_rounds + 1):
        answer = await ask(charge, request_id, request["customer_id"], request["payment_method_id"], request["amount_cents"], request["bill_id"])
        if not answer.unknown:
            return answer.value
        found = await ask(find_charge, request_id)
        if found.outcome in ("charged", "declined"):
            return found.value
        # "not_found" means the provider answered and has never seen our key: nothing was charged.
        seen = "not_charged" if found.outcome == "not_found" else "unknown"
        if attempt_round < settings.charge_rounds:
            await emit(conversation_id, "payment_progress", {"request_id": request_id, "status": "provider_unavailable", "round": attempt_round})
            await DBOS.sleep_async(settings.charge_round_wait_seconds * attempt_round)
    return {"outcome": seen}


@DBOS.workflow(name="settle_payment")
async def settle_payment(request_id: str) -> dict[str, Any]:
    """Runs after the customer's decision is recorded. Returns the request with the bill's status."""
    with logs.bind(payment_request_id=request_id, workflow_id=DBOS.workflow_id):
        request = await load_request(request_id)
        if request["outcome"] == "not_found":
            return request
        conversation_id = request["conversation_id"]
        if request["status"] == "declined":
            # Nothing to process and nothing to explain: code says so, and the agent is not woken.
            await emit(conversation_id, "payment_result", request)
            await tell_customer(request, "declined")
            return request
        if request["status"] not in ("approved", "charging"):
            return request  # already settled

        started = await begin_charge(request_id)
        if started["outcome"] != "charging":
            result = await load_request(request_id)
            await report(result)
            return result

        await tell_customer(request, "accepted")
        await emit(conversation_id, "payment_progress", {"request_id": request_id, "status": "charging"})
        result = await finish(request_id, await _charge(request))
        await report(result)
        return result


@DBOS.workflow(name="report_payment_outcome")
async def report_payment_outcome(request_id: str) -> dict[str, Any]:
    """Tell the conversation about an outcome that a person, not the charge workflow, recorded."""
    with logs.bind(payment_request_id=request_id, workflow_id=DBOS.workflow_id):
        request = await load_request(request_id)
        if request["outcome"] == "found":
            await report(request)
        return request


# ---------------------------------------------------------------- sweep


def _expire_due() -> list[dict[str, Any]]:
    due = db.query("SELECT request_id FROM support.payment_requests WHERE status = 'awaiting_approval' AND expires_at <= now()")
    expired = []
    for row in due:
        request_id = str(row["request_id"])
        if states.move(request_id, "awaiting_approval", "expired", actor="sweep", reason="not_answered_in_time"):
            expired.append(summary(states.get(request_id)))
    return expired


@DBOS.step(name="expire_due")
async def expire_due() -> list[dict[str, Any]]:
    """Close every request whose time to answer has run out. The bill goes back to Overdue."""
    return await asyncio.to_thread(_expire_due)


@DBOS.step(name="find_stranded")
async def find_stranded() -> list[str]:
    """Approved requests whose charge never started, e.g. because the API died between recording the approval and enqueuing the job."""
    rows = await asyncio.to_thread(
        db.query,
        "SELECT request_id FROM support.payment_requests WHERE status = 'approved' "
        "AND updated_at < now() - make_interval(secs => %s)",
        (settings.stranded_after_seconds,),
    )
    return [str(row["request_id"]) for row in rows]


@DBOS.workflow(name="sweep_payment_requests")
async def sweep_payment_requests(scheduled_at: datetime | None = None, context: Any = None) -> dict[str, Any]:
    """Runs on a schedule. Safe to run at any time, any number of times."""
    expired = await expire_due()
    for request in expired:
        await emit(request["conversation_id"], "payment_result", request)
    stranded = await find_stranded()
    for request_id in stranded:
        # The same ID the approval would have used, so a charge that did start is not started twice.
        with SetWorkflowID(child_id(request_id, "settle")):
            await DBOS.start_workflow_async(settle_payment, request_id)
    if expired or stranded:
        log.info("sweep", extra={"expired": [r["request_id"] for r in expired], "stranded": stranded})
    return {"expired": [r["request_id"] for r in expired], "stranded": stranded}
