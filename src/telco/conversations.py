"""Conversations, their turns and the messages the model has seen.

A conversation is a row. A turn is one piece of work for the agent: a customer
message, or a notice written by code. Its ID is also the ID of the workflow
that runs it, so "what happened to this message" has one place to look.

    queued -> running -> completed
                     |-> stopped     (a limit was reached)
                     |-> cancelled   (the customer interrupted it)
                     |-> failed      (an error nothing could recover from)

Every change of status is a conditional update, so running a step twice
changes a turn once.
"""

from __future__ import annotations

import hashlib
from typing import Any

from psycopg.types.json import Jsonb

from . import db

ENDED = ("completed", "stopped", "cancelled", "failed")


async def create(conversation_id: str) -> None:
    await db.execute("INSERT INTO support.conversations (conversation_id) VALUES (%s) ON CONFLICT DO NOTHING", (conversation_id,))


async def get(conversation_id: str) -> dict[str, Any] | None:
    return await db.query_one("SELECT * FROM support.conversations WHERE conversation_id = %s", (conversation_id,))


async def customer_of(conversation_id: str) -> str | None:
    """The customer this conversation was identified as, or ``None``. The only source of "who is this"."""
    row = await get(conversation_id)
    return row["customer_id"] if row else None


async def bind_customer(conversation_id: str, customer_id: str) -> str:
    """Set the conversation's customer if it has none. Returns the customer it now has, which never changes again."""
    async with db.transaction() as conn:
        await conn.execute(
            "UPDATE support.conversations SET customer_id = %s WHERE conversation_id = %s AND customer_id IS NULL",
            (customer_id, conversation_id),
        )
        row = await db.fetch_one(conn, "SELECT customer_id FROM support.conversations WHERE conversation_id = %s", (conversation_id,))
        return row["customer_id"]


async def count_identify_failure(conversation_id: str) -> int:
    row = await db.query_one(
        "UPDATE support.conversations SET identify_failures = identify_failures + 1 WHERE conversation_id = %s "
        "RETURNING identify_failures",
        (conversation_id,),
    )
    return row["identify_failures"]


# ---------------------------------------------------------------- turns


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


async def create_turn(*, turn_id: str, conversation_id: str, origin: str, idempotency_key: str, text: str) -> tuple[dict[str, Any], bool]:
    """Record a turn. Returns the turn and whether this call created it.

    The same (conversation, idempotency key) always gives the same turn: a
    message posted twice, or a step run twice, is one turn.
    """
    async with db.transaction() as conn:
        created = await db.fetch_one(
            conn,
            "INSERT INTO support.turns (turn_id, conversation_id, origin, idempotency_key, request_hash, text) "
            "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (conversation_id, idempotency_key) DO NOTHING RETURNING *",
            (turn_id, conversation_id, origin, idempotency_key, text_hash(text), text),
        )
        if created is not None:
            return created, True
        existing = await db.fetch_one(
            conn,
            "SELECT * FROM support.turns WHERE conversation_id = %s AND idempotency_key = %s", (conversation_id, idempotency_key)
        )
        return existing, False


async def turn(turn_id: str) -> dict[str, Any] | None:
    return await db.query_one("SELECT * FROM support.turns WHERE turn_id = %s", (turn_id,))


async def turns(conversation_id: str) -> list[dict[str, Any]]:
    return await db.query("SELECT * FROM support.turns WHERE conversation_id = %s ORDER BY created_at, turn_id", (conversation_id,))


async def begin_turn(turn_id: str, model: str, compaction_id: str | None = None) -> dict[str, Any] | None:
    """Mark a queued turn as running. Returns the turn, or ``None`` if it does not exist or has already ended.

    ``compaction_id`` names the summary this turn is to be sent (see
    ``context/summaries.py``), or is ``None`` for none. It is saved in the
    same update, so it is chosen once: a second call changes nothing, and the
    row it returns says what the first call chose.
    """
    async with db.transaction() as conn:
        await conn.execute(
            "UPDATE support.turns SET status = 'running', started_at = now(), model = %s, compaction_id = %s "
            "WHERE turn_id = %s AND status = 'queued'",
            (model, compaction_id, turn_id),
        )
        row = await db.fetch_one(conn, "SELECT * FROM support.turns WHERE turn_id = %s", (turn_id,))
        return row if row is not None and row["status"] == "running" else None


async def progress(turn_id: str) -> dict[str, Any]:
    """How long the turn has run, when it started (seconds since 1970), and whether it has been asked to stop."""
    row = await db.query_one(
        "SELECT coalesce(extract(epoch FROM now() - started_at), 0)::float AS seconds, "
        "extract(epoch FROM started_at)::float AS started, cancel_requested_at IS NOT NULL AS cancel "
        "FROM support.turns WHERE turn_id = %s",
        (turn_id,),
    )
    if row is None:
        return {"seconds": 0.0, "started": None, "cancel": False}
    return {"seconds": row["seconds"], "started": row["started"], "cancel": row["cancel"]}


async def request_cancel(turn_id: str) -> dict[str, Any] | None:
    """Ask a turn to stop. Returns the turn, or ``None`` if there is no such turn.

    The request is a timestamp on the turn's row, written once: asking twice
    changes nothing, and a turn that has already ended is left as it is.
    """
    async with db.transaction() as conn:
        await conn.execute(
            "UPDATE support.turns SET cancel_requested_at = now() WHERE turn_id = %s AND cancel_requested_at IS NULL "
            "AND status IN ('queued', 'running')",
            (turn_id,),
        )
        return await db.fetch_one(conn, "SELECT * FROM support.turns WHERE turn_id = %s", (turn_id,))


async def cancel_requested(turn_id: str) -> bool:
    row = await db.query_one("SELECT cancel_requested_at IS NOT NULL AS cancel FROM support.turns WHERE turn_id = %s", (turn_id,))
    return bool(row and row["cancel"])


async def cancel_requested_among(turn_ids: list[str]) -> list[str]:
    """Those of these turns that have been asked to stop."""
    if not turn_ids:
        return []
    rows = await db.query("SELECT turn_id FROM support.turns WHERE turn_id = ANY(%s::uuid[]) AND cancel_requested_at IS NOT NULL", (turn_ids,))
    return [str(row["turn_id"]) for row in rows]


async def history(conversation_id: str) -> list[dict[str, Any]]:
    """Every message saved in this conversation, as ``[{"turn_id", "messages", "compaction_id"}]``: oldest turn first, messages as saved JSON.

    This is the whole conversation. What a model is sent of it may be shorter:
    see ``context/elision.py`` and ``context/compaction.py``. ``compaction_id``
    names the summary that turn was sent in place of its older turns, or is ``None``.
    """
    return await db.query(
        "SELECT m.turn_id::text, m.messages, t.compaction_id::text FROM support.messages m JOIN support.turns t USING (turn_id) "
        "WHERE m.conversation_id = %s ORDER BY t.created_at, t.turn_id",
        (conversation_id,),
    )


async def finish_turn(
    *, turn_id: str, conversation_id: str, status: str, reason: str | None, reply: str | None,
    references: list[dict[str, Any]], messages: list[Any], usage: dict[str, Any],
) -> bool:  # fmt: skip
    """End a running turn and save what the model saw, in one transaction. False if the turn was not running."""
    async with db.transaction() as conn:
        ended = await db.fetch_one(
            conn,
            "UPDATE support.turns SET status = %s, reason = %s, reply = %s, reply_references = %s, usage = %s, "
            "finished_at = now() WHERE turn_id = %s AND status = 'running' RETURNING turn_id",
            (status, reason, reply, Jsonb(references), Jsonb(usage), turn_id),
        )
        if ended is None:
            return False
        if messages:
            await conn.execute(
                "INSERT INTO support.messages (turn_id, conversation_id, messages) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                (turn_id, conversation_id, Jsonb(messages)),
            )
        return True


async def record_statement(
    *, turn_id: str, conversation_id: str, idempotency_key: str, text: str, reply: str, messages: list[Any]
) -> bool:
    """Save a turn that code wrote itself: no model ran, and it is complete from the start. False if it already exists."""
    async with db.transaction() as conn:
        created = await db.fetch_one(
            conn,
            "INSERT INTO support.turns (turn_id, conversation_id, origin, idempotency_key, request_hash, text, status, reply, "
            "started_at, finished_at) VALUES (%s, %s, 'system', %s, %s, %s, 'completed', %s, now(), now()) "
            "ON CONFLICT DO NOTHING RETURNING turn_id",
            (turn_id, conversation_id, idempotency_key, text_hash(text), text, reply),
        )
        if created is None:
            return False
        await conn.execute(
            "INSERT INTO support.messages (turn_id, conversation_id, messages) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
            (turn_id, conversation_id, Jsonb(messages)),
        )
        return True


def public_turn(row: dict[str, Any]) -> dict[str, Any]:
    """A turn as plain data, for the API."""
    return {
        "turn_id": str(row["turn_id"]),
        "conversation_id": str(row["conversation_id"]),
        "origin": row["origin"],
        "status": row["status"],
        "reason": row["reason"],
        "text": row["text"],
        "reply": row["reply"],
        "references": row["reply_references"] or [],
        "model": row["model"],
        # The decision that wrote the summary this turn was sent in place of its older turns, or None.
        "compaction_id": str(row["compaction_id"]) if row.get("compaction_id") else None,
        "usage": row["usage"],
        "created_at": row["created_at"].isoformat(),
        "finished_at": row["finished_at"].isoformat() if row["finished_at"] else None,
    }


# ---------------------------------------------------------------- handoffs


async def record_handoff(*, handoff_id: str, conversation_id: str, turn_id: str, customer_id: str | None, reason: str) -> None:
    await db.execute(
        "INSERT INTO support.handoffs (handoff_id, conversation_id, turn_id, customer_id, reason) VALUES (%s, %s, %s, %s, %s) "
        "ON CONFLICT (handoff_id) DO NOTHING",
        (handoff_id, conversation_id, turn_id, customer_id, reason),
    )


async def handoffs(conversation_id: str) -> list[dict[str, Any]]:
    return await db.query("SELECT * FROM support.handoffs WHERE conversation_id = %s ORDER BY created_at", (conversation_id,))
