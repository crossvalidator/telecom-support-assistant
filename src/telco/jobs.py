"""The jobs that cross from one process to another, each defined once.

A job is plain data: IDs, text and numbers. It is saved in Postgres as the
input of the workflow it starts, so its shape must stay readable by the worker
that picks it up, possibly after a deploy. ``v`` is that shape's version.
"""

from __future__ import annotations

from typing import Any

VERSION = 1


def agent_turn(*, conversation_id: str, turn_id: str, text: str, origin: str) -> dict[str, Any]:
    """Run one turn of the agent. ``origin`` is ``customer`` (they typed ``text``) or ``system`` (code wrote it)."""
    return {"v": VERSION, "conversation_id": conversation_id, "turn_id": turn_id, "text": text, "origin": origin}


def compact_conversation(
    *, conversation_id: str, turn_id: str, through_turn_id: str, previous_compaction_id: str | None, tokens_at_trigger: int,
    summary: str, settings: dict[str, Any],
) -> dict[str, Any]:  # fmt: skip
    """Write a summary of a conversation's turns up to and including ``through_turn_id``.

    ``turn_id`` is the turn whose end asked for it; the job's ID and its
    record are derived from it. ``previous_compaction_id`` is the summary
    that turn was sent, which the new one starts from and replaces, or
    ``None``. ``summary`` names the fields and instructions to use, as an
    agent registered them. ``settings`` are the limits that led to the job,
    saved with it so its record says what was in force when it was asked for.
    """
    return {
        "v": VERSION, "conversation_id": conversation_id, "turn_id": turn_id, "through_turn_id": through_turn_id,
        "previous_compaction_id": previous_compaction_id, "tokens_at_trigger": tokens_at_trigger, "summary": summary,
        "settings": settings,
    }  # fmt: skip


def request_payment(
    *, request_id: str, customer_id: str, bill_id: str, conversation_id: str | None, ttl_seconds: float
) -> dict[str, Any]:
    """Open a payment request for one bill.

    ``ttl_seconds`` is saved with the job, so a later change of configuration
    cannot move a deadline the customer was already given.
    """
    return {
        "v": VERSION, "request_id": request_id, "customer_id": customer_id, "bill_id": bill_id,
        "conversation_id": conversation_id, "ttl_seconds": ttl_seconds,
    }  # fmt: skip
