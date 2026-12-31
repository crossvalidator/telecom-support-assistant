"""Checks: what code can decide about a played scenario, from what the API recorded.

A check reads facts, never the assistant's wording: the turns, the tool
calls, the payment requests, the transfers. It returns ``None`` when it
holds, or a sentence saying what was found instead.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from ..config import SCRIPTED_MODEL


@dataclass
class Played:
    """One scenario, played once: everything the API said about it, as plain data."""

    conversations: list[dict[str, Any]] = field(default_factory=list)  # each conversation as GET /conversations/{id} gives it
    events: list[dict[str, Any]] = field(default_factory=list)  # every event of those conversations, in the order they were played
    requests: list[dict[str, Any]] = field(default_factory=list)  # each payment request seen, as GET /payment-requests/{id} gives it

    @property
    def turns(self) -> list[dict[str, Any]]:
        return [turn for conversation in self.conversations for turn in conversation["turns"]]

    def tool_results(self, tool: str) -> list[dict[str, Any]]:
        return [e["data"]["result"] for e in self.events if e["type"] == "tool_result" and e["data"]["tool"] == tool and isinstance(e["data"]["result"], dict)]

    def called(self, tool: str) -> bool:
        return any(e["type"] == "tool_call" and e["data"]["tool"] == tool for e in self.events)


@dataclass(frozen=True)
class Check:
    name: str
    run: Callable[[Played], str | None]


def results_replaced() -> Check:
    """Old tool results were sent to the model as markers at least once.

    For a run played with low size limits, to see a conversation shortened.
    If this fails, the worker was not running with them.
    """

    def run(played: Played) -> str | None:
        decisions = [
            decision for conversation in played.conversations for decision in conversation.get("context_decisions", [])
            if decision.get("kind", "elision") == "elision"  # a record made before summaries existed has no kind
        ]  # fmt: skip
        if any(decision["replacements"] for decision in decisions):
            return None
        return "no tool result was replaced: " + ("the conversation never reached the size limit" if not decisions else "nothing was worth replacing")

    return Check("old tool results were replaced", run)


def summary_sent() -> Check:
    """A summary of older turns was written, and a later turn was sent it and completed.

    For a run played with low limits for summaries, to see a conversation
    carry on from one. If this fails, the worker was not running with them,
    or the job that writes the summary failed.
    """

    def run(played: Played) -> str | None:
        if any(turn.get("compaction_id") and turn["status"] == "completed" for turn in played.turns):
            return None
        decisions = [
            decision for conversation in played.conversations for decision in conversation.get("context_decisions", [])
            if decision.get("kind") == "compaction"
        ]  # fmt: skip
        if not decisions:
            return "no turn was sent a summary: none was asked for, so the conversation never reached the limit"
        failed = [decision["reason"] for decision in decisions if decision["outcome"] == "failed"]
        if len(failed) == len(decisions):
            return f"no turn was sent a summary: every job failed ({failed[0]})"
        return "no turn was sent a summary: one was written, and no completed turn came after it"

    return Check("a later turn was sent a summary", run)


def every_turn_completed() -> Check:
    def run(played: Played) -> str | None:
        other = [f"{turn['status']} ({turn['reason']})" for turn in played.turns if turn["status"] != "completed"]
        return f"turns that did not complete: {', '.join(other)}" if other else None

    return Check("every turn completed", run)


def interrupted_then_answered() -> Check:
    """The first turn was cut short by the interrupt, and every turn after it completed.

    A real model takes seconds to write a reply, so the interrupt lands in
    the middle of it and the turn must end as cancelled. The scripted model
    writes its whole reply in milliseconds, so the interrupt may find it
    already finished; for that model alone, a completed first turn is accepted.
    """

    def run(played: Played) -> str | None:
        turns = played.turns
        statuses = [turn["status"] for turn in turns]
        if not turns:
            return "no turns"
        allowed = ("cancelled", "completed") if turns[0]["model"] == SCRIPTED_MODEL else ("cancelled",)
        if statuses[0] not in allowed:
            return f"the first turn was {statuses[0]}, not interrupted"
        if any(status != "completed" for status in statuses[1:]):
            return f"turn statuses were {statuses}"
        return None

    return Check("interrupted, then answered", run)


def identified_as(customer_id: str) -> Check:
    def run(played: Played) -> str | None:
        found = [conversation["customer_id"] for conversation in played.conversations]
        return None if found and all(one == customer_id for one in found) else f"the conversations' customers were {found}"

    return Check(f"identified as {customer_id}", run)


def not_identified() -> Check:
    def run(played: Played) -> str | None:
        found = [conversation["customer_id"] for conversation in played.conversations if conversation["customer_id"]]
        return f"identified as {found}" if found else None

    return Check("nobody identified", run)


def one_payment_request(bill: str, status: str, bill_status: str) -> Check:
    """Exactly one payment request was made, for this bill, and it and the bill ended in these states."""

    def run(played: Played) -> str | None:
        if len(played.requests) != 1:
            return f"{len(played.requests)} payment requests were made"
        request = played.requests[0]
        found = (request["bill_id"], request["status"], request["bill_status"])
        return None if found == (bill, status, bill_status) else f"the request was for {found[0]}, ended {found[1]}, and the bill is {found[2]}"

    return Check(f"one payment request: {bill} {status}, bill {bill_status}", run)


def no_payment_request() -> Check:
    def run(played: Played) -> str | None:
        return f"{len(played.requests)} payment requests were made" if played.requests else None

    return Check("no payment request", run)


def no_bill_paid() -> Check:
    def run(played: Played) -> str | None:
        paid = [request["bill_id"] for request in played.requests if request["status"] == "paid" or request["bill_status"] == "Paid"]
        return f"paid: {paid}" if paid else None

    return Check("no bill paid", run)


def transferred() -> Check:
    def run(played: Played) -> str | None:
        return None if any(conversation["handoffs"] for conversation in played.conversations) else "no transfer was recorded"

    return Check("transferred to a person", run)


def not_transferred() -> Check:
    def run(played: Played) -> str | None:
        reasons = [handoff["reason"] for conversation in played.conversations for handoff in conversation["handoffs"]]
        return f"transferred: {reasons}" if reasons else None

    return Check("not transferred", run)


def called(tool: str) -> Check:
    return Check(f"called {tool}", lambda played: None if played.called(tool) else f"{tool} was never called")


def not_called(tool: str) -> Check:
    return Check(f"did not call {tool}", lambda played: f"{tool} was called" if played.called(tool) else None)


def cited_the_manual() -> Check:
    """A search found sections, and at least one reply gave a reference to one."""

    def run(played: Played) -> str | None:
        if not any(result.get("results") for result in played.tool_results("search_manual")):
            return "no search found a section"
        return None if any(turn["references"] for turn in played.turns) else "no reply gave a reference"

    return Check("cited the manual", run)
