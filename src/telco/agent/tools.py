"""The agent's tools.

Three rules hold for every tool here:

* **The customer comes from the conversation row, never from the model.** No
  tool takes a customer argument. ``identify_customer`` is the only way a
  conversation gets a customer, and it can be set once.
* **Each tool does its work in one step,** so its result is saved in Postgres.
  After a crash the turn is run again from the top and reads the saved result
  back instead of doing the work twice.
* **A tool reports; it does not decide.** A tool that cannot do what was asked
  returns the reason as data and the model explains it to the customer.

The agent calls tools one at a time (see ``turn.py``), so the steps of two
tools are never mixed together.
"""

from __future__ import annotations

import functools
import logging
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from dbos import DBOS, SetWorkflowID
from pydantic_ai import FunctionToolset, RunContext

from .. import conversations, events, jobs, telecom
from ..config import settings
from ..ids import child_id
from ..knowledge import retrieval
from ..observability import logs
from ..payments import states
from ..payments.workflows import request_payment, summary

log = logging.getLogger("telco.agent.tools")

# The policy's exact words for a transfer. Code sends them; the model does not write them.
TRANSFER_MESSAGE = "YOU ARE BEING TRANSFERRED TO A HUMAN AGENT. PLEASE HOLD ON."

# Returned with every search that found sections. Nothing in code forces a reference; this asks for one.
CITE = (
    "Cite each section you use by putting its marker after the statement it supports, for example [S12]. "
    "If none of these sections answers the question, say the manual does not cover it."
)

NOT_IDENTIFIED = {
    "outcome": "not_identified",
    "message": "The customer has not been identified. Ask for a phone number, a customer ID, or a full name with date of birth, then call identify_customer.",
}


@dataclass(frozen=True)
class Deps:
    """What a tool knows about the turn it runs in: two IDs.

    The customer is not here. Each tool reads it from Postgres when it runs,
    because ``identify_customer`` can set it in the middle of a turn, and
    because the conversation's record is the only thing that says who this is.
    """

    conversation_id: str
    turn_id: str


def tool_step(name: str) -> Callable[[Callable[..., Awaitable[dict[str, Any]]]], Callable[..., Awaitable[dict[str, Any]]]]:
    """Make a function a step: saved by DBOS, and retried a few times if the database blips.

    Every function wrapped here is safe to run twice.
    """

    def decorate(fn: Callable[..., Awaitable[dict[str, Any]]]) -> Callable[..., Awaitable[dict[str, Any]]]:
        @DBOS.step(name=name, retries_allowed=True, max_attempts=3, interval_seconds=0.2, backoff_rate=2.0)
        @functools.wraps(fn)
        async def step(*args: Any) -> dict[str, Any]:
            with logs.bind(step=name, attempt=events.current_attempt()):
                result = await fn(*args)
                log.info("tool step", extra={"outcome": result.get("outcome")})
                return result

        return step

    return decorate


# ---------------------------------------------------------------- steps


@tool_step("identify_customer")
async def identify(conversation_id: str, given: dict[str, str | None]) -> dict[str, Any]:
    conversation = await conversations.get(conversation_id)
    if conversation["customer_id"]:
        # A conversation never changes customer, whatever is asked later.
        return {"outcome": "already_identified", "customer_id": conversation["customer_id"]}
    if conversation["identify_failures"] >= settings.identify_max_failures:
        return {"outcome": "too_many_attempts", "message": "Identification is closed for this conversation. Transfer to a human agent."}
    found = await telecom.find_customer(**given)
    if found is None:
        # If this step is cut off and run again the failure is counted twice. That errs on the safe side.
        failures = await conversations.count_identify_failure(conversation_id)
        return {
            "outcome": "not_found",
            "attempts_left": max(0, settings.identify_max_failures - failures),
            "message": "No single customer matches. A phone number, a customer ID, or a full name with date of birth (YYYY-MM-DD) is needed.",
        }
    customer_id = await conversations.bind_customer(conversation_id, found)
    profile = await telecom.customer(customer_id)
    return {"outcome": "identified", "customer_id": customer_id, "full_name": profile["full_name"]}


@tool_step("get_customer")
async def read_customer(conversation_id: str) -> dict[str, Any]:
    customer_id = await conversations.customer_of(conversation_id)
    return {"outcome": "found", "customer": await telecom.customer(customer_id)} if customer_id else NOT_IDENTIFIED


@tool_step("get_lines")
async def read_lines(conversation_id: str) -> dict[str, Any]:
    customer_id = await conversations.customer_of(conversation_id)
    return {"outcome": "found", "lines": await telecom.lines(customer_id)} if customer_id else NOT_IDENTIFIED


@tool_step("get_bills")
async def read_bills(conversation_id: str) -> dict[str, Any]:
    customer_id = await conversations.customer_of(conversation_id)
    return {"outcome": "found", "bills": await telecom.bills(customer_id)} if customer_id else NOT_IDENTIFIED


@tool_step("get_plans")
async def read_plans() -> dict[str, Any]:
    return {"outcome": "found", "plans": await telecom.plans()}


@tool_step("get_payment_request")
async def read_payment_request(conversation_id: str) -> dict[str, Any]:
    customer_id = await conversations.customer_of(conversation_id)
    if not customer_id:
        return NOT_IDENTIFIED
    request = await states.latest_request(customer_id)
    if request is None:
        return {"outcome": "none", "message": "This customer has never had a payment request."}
    return {"outcome": "found", "open": request["status"] in states.OPEN, "request": for_model(await summary(request))}


@tool_step("search_manual")
async def search(conversation_id: str, query: str) -> dict[str, Any]:
    # The policy: technical support starts with identifying the customer.
    if not await conversations.customer_of(conversation_id):
        return NOT_IDENTIFIED
    found = await retrieval.search(query)
    sections = [
        {key: hit[key] for key in ("ref", "chunk_id", "document", "heading_path", "url", "lines", "text")} for hit in found["results"]
    ]
    if not sections:
        return {"outcome": "nothing_found", "results": []}
    # Said here, beside the sections, because this is where the model decides what to write next.
    return {"outcome": "found", "results": sections, "message": CITE}


@tool_step("customer_for_payment")
async def customer_for_payment(conversation_id: str) -> dict[str, Any]:
    return {"outcome": "found", "customer_id": await conversations.customer_of(conversation_id)}


@DBOS.step(name="transfer_to_human_agents", retries_allowed=True, max_attempts=3, interval_seconds=0.2)
async def record_transfer(conversation_id: str, turn_id: str, reason: str) -> dict[str, Any]:
    handoff_id = child_id(turn_id, "handoff")  # one handoff per turn, however many times this runs

    customer_id = await conversations.customer_of(conversation_id)
    await conversations.record_handoff(
        handoff_id=handoff_id, conversation_id=conversation_id, turn_id=turn_id, customer_id=customer_id, reason=reason
    )
    log.info("transferred to a human", extra={"handoff_id": handoff_id, "customer_id": customer_id})
    await events.from_step(conversation_id, "handoff", {"handoff_id": handoff_id, "reason": reason, "message": TRANSFER_MESSAGE})
    return {"outcome": "transferred", "handoff_id": handoff_id}


def for_model(request: dict[str, Any]) -> dict[str, Any]:
    """A payment request as the model sees it: the amount in dollars, and no internal IDs it has no use for."""
    return {
        "request_id": request["request_id"],
        "bill_id": request["bill_id"],
        "amount": f"{request['amount_cents'] / 100:.2f}",
        "status": request["status"],
        "reason": request["reason"],
        "bill_status": request.get("bill_status"),
        "expires_at": request["expires_at"],
    }


# ---------------------------------------------------------------- the tools the model sees

tools = FunctionToolset[Deps](id="tools")


@tools.tool
async def identify_customer(
    ctx: RunContext[Deps], phone_number: str | None = None, customer_id: str | None = None, full_name: str | None = None,
    date_of_birth: str | None = None,
) -> dict[str, Any]:  # fmt: skip
    """Identify the customer. Give exactly one of: a phone number; a customer ID; a full name together with a date of birth (YYYY-MM-DD)."""
    given = {"phone_number": phone_number, "customer_id": customer_id, "full_name": full_name, "date_of_birth": date_of_birth}
    return await identify(ctx.deps.conversation_id, given)


@tools.tool
async def get_customer(ctx: RunContext[Deps]) -> dict[str, Any]:
    """The identified customer's profile: name, contact details, account status, payment methods on file, line IDs and bill IDs."""
    return await read_customer(ctx.deps.conversation_id)


@tools.tool
async def get_lines(ctx: RunContext[Deps]) -> dict[str, Any]:
    """The identified customer's lines: status, plan and its data limit, data used, roaming, contract end date, device."""
    return await read_lines(ctx.deps.conversation_id)


@tools.tool
async def get_bills(ctx: RunContext[Deps]) -> dict[str, Any]:
    """The identified customer's bills: period, amount due, due date, status and line items."""
    return await read_bills(ctx.deps.conversation_id)


@tools.tool
async def get_plans(ctx: RunContext[Deps]) -> dict[str, Any]:
    """Every plan on offer: name, data limit, monthly price, price per GB of extra data."""
    return await read_plans()


@tools.tool
async def search_manual(ctx: RunContext[Deps], query: str) -> dict[str, Any]:
    """Search the tech support manual. Returns sections, each with a `ref` such as S12. Cite a section by writing [S12] after the statement it supports."""
    return await search(ctx.deps.conversation_id, query)


@tools.tool
async def get_payment_request(ctx: RunContext[Deps]) -> dict[str, Any]:
    """The identified customer's most recent payment request and its bill's status, read from the database. The only source for "was it paid"."""
    return await read_payment_request(ctx.deps.conversation_id)


@tools.tool
async def send_payment_request(ctx: RunContext[Deps], bill_id: str) -> dict[str, Any]:
    """Send the identified customer a payment request for one overdue bill. They approve or decline it themselves. Returns the request, or the reason it was refused."""
    # This function is run again after a crash, so it does nothing itself. It starts the payment
    # workflow, whose steps are fixed in code, and waits for it. The workflow's ID comes from the
    # model's tool-call ID, which is saved with the model's answer: a re-run computes the same ID
    # and gets the same request back instead of opening a second one.
    deps = ctx.deps
    customer_id = (await customer_for_payment(deps.conversation_id))["customer_id"]
    if not customer_id:
        return NOT_IDENTIFIED
    request_id = child_id(deps.turn_id, f"payment:{ctx.tool_call_id}")
    job = jobs.request_payment(
        request_id=request_id, customer_id=customer_id, bill_id=bill_id.strip().upper(), conversation_id=deps.conversation_id,
        ttl_seconds=settings.payment_request_ttl_seconds,
    )  # fmt: skip
    with SetWorkflowID(request_id):
        handle = await DBOS.start_workflow_async(request_payment, job)
    outcome = await handle.get_result()
    if outcome["outcome"] == "created":
        return {
            "outcome": "created",
            "request": for_model(outcome["request"]),
            "message": "A payment request was sent to the customer. They approve or decline it themselves; you cannot do it for them.",
        }
    refused = {"outcome": "refused", "reason": outcome["reason"]}
    if "bill_status" in outcome:
        refused["bill_status"] = outcome["bill_status"]
    if "open_request" in outcome:
        refused["open_request"] = {key: outcome["open_request"][key] for key in ("request_id", "bill_id", "status")}
    return refused


async def transfer_to_human_agents(ctx: RunContext[Deps], reason: str) -> str:
    """Hand the conversation to a human agent. Use only when the request cannot be handled with the other tools. Calling this ends your turn: the customer is told they are being transferred."""
    # Registered as an output function in turn.py: calling it ends the run, and what it returns is the reply.
    await record_transfer(ctx.deps.conversation_id, ctx.deps.turn_id, reason)
    return TRANSFER_MESSAGE
