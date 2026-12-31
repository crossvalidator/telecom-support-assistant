"""The record of summaries: which older turns of a conversation are sent to the model as a summary, and the summary.

A summary is written by a job (``compacting.py``) that a turn's end asked
for. When the job ends it saves one decision in
``support.context_decisions``, of kind ``compaction``:

* with the outcome ``compacted``, and one row in
  ``support.context_replacements`` holding the summary and the last turn it
  covers;
* or with the outcome ``failed`` and the reason, and no summary.

Both tables are only ever added to, and there is no function here that
changes or deletes a row. A newer summary does not change an older one: a
turn's own row says which summary it was sent (``support.turns.compaction_id``).

A job that has not ended has no row here. Its state is DBOS's, under the same ID.
"""

from __future__ import annotations

from typing import Any

from psycopg.types.json import Jsonb

from .. import db
from ..ids import child_id
from . import replacements
from .compaction import COMPACTED, FAILED
from .replacements import COMPACTION, decide

_COLUMNS = (
    "d.decision_id::text, d.number, d.turn_id::text, r.target_turn_id::text AS through_turn_id, r.replaced_with AS summary, "
    "r.rule_version AS version, r.characters_before, r.characters_after, d.created_at"
)
_FROM = "FROM support.context_replacements r JOIN support.context_decisions d USING (decision_id)"


def decision_id(turn_id: str) -> str:
    """The end of a turn asks for at most one summary, so the turn's ID gives the decision's. It is also the job's ID."""
    return child_id(turn_id, "compaction")


async def save(
    *, conversation_id: str, turn_id: str, through_turn_id: str, summary: dict[str, Any], version: int, characters_before: int,
    characters_after: int, tokens_at_trigger: int, settings: dict[str, Any],
) -> bool:  # fmt: skip
    """Save a finished summary and its decision in one transaction. False if this turn's decision was already saved.

    ``turn_id`` is the turn whose end asked for the summary and
    ``through_turn_id`` the last turn it covers. ``summary`` is JSON that
    fits the agent's schema, of the ``version`` given.
    """
    this = decision_id(turn_id)
    async with db.transaction() as conn:
        saved = await decide(
            conn, decision_id=this, conversation_id=conversation_id, turn_id=turn_id, kind=COMPACTION,
            tokens_at_trigger=tokens_at_trigger, outcome=COMPACTED, tokens_freed=None, settings=settings,
        )  # fmt: skip
        if not saved:
            return False
        await conn.execute(
            "INSERT INTO support.context_replacements (replacement_id, decision_id, conversation_id, kind, target_turn_id, "
            "replaced_with, rule_version, characters_before, characters_after) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (child_id(this, "summary"), this, conversation_id, COMPACTION, through_turn_id, Jsonb(summary), version,
             characters_before, characters_after),
        )  # fmt: skip
    return True


async def fail(*, conversation_id: str, turn_id: str, tokens_at_trigger: int, reason: str, settings: dict[str, Any]) -> bool:
    """Record that the job a turn's end asked for ended without a summary. False if this turn's decision was already saved."""
    async with db.transaction() as conn:
        return await decide(
            conn, decision_id=decision_id(turn_id), conversation_id=conversation_id, turn_id=turn_id, kind=COMPACTION,
            tokens_at_trigger=tokens_at_trigger, outcome=FAILED, tokens_freed=None, settings=settings, reason=reason,
        )  # fmt: skip


async def newest(conversation_id: str) -> dict[str, Any] | None:
    """The conversation's most recent finished summary, or ``None`` if it has none.

    As ``{"decision_id", "through_turn_id", "summary", ...}``: what
    ``Compaction.view`` and ``Compaction.plan`` take.
    """
    return await db.query_one(f"SELECT {_COLUMNS} {_FROM} WHERE r.conversation_id = %s AND r.kind = %s ORDER BY d.number DESC LIMIT 1", (conversation_id, COMPACTION))


async def get(decision: str | None) -> dict[str, Any] | None:
    """The summary one decision saved, or ``None`` if there is none: the decision is unknown, or its job failed."""
    if decision is None:
        return None
    return await db.query_one(f"SELECT {_COLUMNS} {_FROM} WHERE r.decision_id = %s AND r.kind = %s", (decision, COMPACTION))


async def view(conversation_id: str) -> list[dict[str, Any]]:
    """Every decision taken in a conversation, of either kind, oldest first, as plain data for a reader outside this process.

    As ``replacements.view`` gives them, and each with a ``summary``: for a
    decision that wrote one, the last turn it covers, its fields as the model
    wrote them, and the size of what it read and wrote. ``None`` for any
    other decision.
    """
    written = {row["decision_id"]: row for row in await db.query(f"SELECT {_COLUMNS} {_FROM} WHERE r.conversation_id = %s AND r.kind = %s", (conversation_id, COMPACTION))}
    decisions = await replacements.view(conversation_id)
    for decision in decisions:
        row = written.get(decision["decision_id"])
        decision["summary"] = row and {
            "through_turn_id": row["through_turn_id"], "version": row["version"], "fields": row["summary"],
            "characters_before": row["characters_before"], "characters_after": row["characters_after"],
        }  # fmt: skip
    return decisions
