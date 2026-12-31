"""The record of what is sent to the model differently from what is saved.

Two tables, both only ever added to. ``support.context_decisions`` has one
row each time the start of a turn found the conversation over its size limit,
whatever was decided. ``support.context_replacements`` has one row per tool
result that is sent as a marker, with the marker itself.

There is no function here that changes or deletes a row. What the model was
sent at any turn can be rebuilt from the saved messages and these rows.
"""

from __future__ import annotations

from typing import Any

from psycopg.types.json import Jsonb

from .. import db
from ..ids import child_id

# The two kinds of decision, and of replacement.
ELISION = "elision"  # a tool result is sent as a marker
COMPACTION = "compaction"  # the older turns are sent as one summary: see summaries.py

_COLUMNS = (
    "r.replacement_id::text, r.decision_id::text, d.number AS decision_number, d.turn_id::text AS decision_turn_id, r.kind, "
    "r.target_turn_id::text, r.target_tool_call_id, r.tool, r.replaced_with, r.rule_version, r.characters_before, r.characters_after"
)


def decision_id(turn_id: str) -> str:
    """A turn takes at most one decision, so the turn's ID gives the decision's."""
    return child_id(turn_id, "context-decision")


async def decide(
    conn: db.Connection, *, decision_id: str, conversation_id: str, turn_id: str, kind: str, tokens_at_trigger: int, outcome: str,
    tokens_freed: int | None, settings: dict[str, Any], reason: str | None = None,
) -> bool:  # fmt: skip
    """Save one decision, of either kind, on a transaction the caller holds. False if it was already saved.

    The one place a decision is written. A conversation's decisions are
    numbered in the order they are saved, and a turn's start and a summary
    job's end can save at the same moment, so the conversation's row is
    locked first and the two take their numbers one after the other.
    """
    await conn.execute("SELECT 1 FROM support.conversations WHERE conversation_id = %s FOR UPDATE", (conversation_id,))
    saved = await db.fetch_one(
        conn,
        "INSERT INTO support.context_decisions "
        "(decision_id, conversation_id, number, turn_id, kind, tokens_at_trigger, outcome, tokens_freed, settings, reason) "
        "SELECT %s, %s, coalesce(max(number), 0) + 1, %s, %s, %s, %s, %s, %s, %s FROM support.context_decisions WHERE conversation_id = %s "
        "ON CONFLICT (decision_id) DO NOTHING RETURNING decision_id",
        (decision_id, conversation_id, turn_id, kind, tokens_at_trigger, outcome, tokens_freed, Jsonb(settings), reason, conversation_id),
    )  # fmt: skip
    return saved is not None


async def record(*, conversation_id: str, turn_id: str, decision: dict[str, Any], settings: dict[str, Any]) -> bool:
    """Save a decision and its replacements in one transaction. False if this turn's decision was already saved.

    ``decision`` is what ``Elision.plan`` returns. Calling this twice for one
    turn saves the first call's decision and nothing of the second, so a step
    that runs again cannot add to a decision that is already on record.
    """
    this = decision_id(turn_id)
    async with db.transaction() as conn:
        saved = await decide(
            conn, decision_id=this, conversation_id=conversation_id, turn_id=turn_id, kind=ELISION,
            tokens_at_trigger=decision["tokens_at_trigger"], outcome=decision["outcome"], tokens_freed=decision["tokens_freed"], settings=settings,
        )  # fmt: skip
        if not saved:
            return False
        for replacement in decision["replacements"]:
            target = f"{replacement['target_turn_id']}:{replacement['target_tool_call_id']}"
            await conn.execute(
                "INSERT INTO support.context_replacements (replacement_id, decision_id, conversation_id, kind, target_turn_id, "
                "target_tool_call_id, tool, replaced_with, rule_version, characters_before, characters_after) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (child_id(this, f"replacement:{target}"), this, conversation_id, ELISION, replacement["target_turn_id"],
                 replacement["target_tool_call_id"], replacement["tool"], Jsonb(replacement["replaced_with"]),
                 replacement["rule_version"], replacement["characters_before"], replacement["characters_after"]),
            )  # fmt: skip
    return True


async def of(conversation_id: str, *, as_of_turn: str | None = None) -> list[dict[str, Any]]:
    """A conversation's replaced tool results, in the order they were decided. Summaries are not among them: see summaries.py.

    With ``as_of_turn``, only those decided at or before the start of that
    turn: what was in force when that turn's model calls were made.
    """
    sql = (
        f"SELECT {_COLUMNS} FROM support.context_replacements r JOIN support.context_decisions d USING (decision_id) "
        "WHERE r.conversation_id = %s AND r.kind = %s"
    )
    params: list[Any] = [conversation_id, ELISION]
    if as_of_turn is not None:
        # Turns are ordered as the history is: by when they were created, then by ID.
        sql += (
            " AND (SELECT (t.created_at, t.turn_id) FROM support.turns t WHERE t.turn_id = d.turn_id)"
            " <= (SELECT (t.created_at, t.turn_id) FROM support.turns t WHERE t.turn_id = %s)"
        )
        params.append(as_of_turn)
    return await db.query(sql + " ORDER BY d.number, r.replacement_id", params)


async def view(conversation_id: str) -> list[dict[str, Any]]:
    """A conversation's decisions with the results each replaced, oldest first, as plain data for a reader outside this process.

    A decision about a summary is listed with its kind and, if it failed, the reason.
    """
    replaced = await of(conversation_id)
    return [
        {
            "decision_id": decision["decision_id"],
            "number": decision["number"], "kind": decision["kind"], "turn_id": decision["turn_id"], "outcome": decision["outcome"],
            "reason": decision["reason"],
            "tokens_at_trigger": decision["tokens_at_trigger"], "tokens_freed": decision["tokens_freed"],
            "settings": decision["settings"], "at": decision["created_at"].isoformat(),
            "replacements": [
                {key: row[key] for key in ("tool", "target_turn_id", "target_tool_call_id", "replaced_with", "characters_before", "characters_after")}
                for row in replaced if row["decision_number"] == decision["number"]
            ],
        }
        for decision in await decisions(conversation_id)
    ]  # fmt: skip


async def decisions(conversation_id: str) -> list[dict[str, Any]]:
    """Every decision taken in a conversation, of either kind, oldest first, including those that replaced nothing."""
    return await db.query(
        "SELECT decision_id::text, number, kind, turn_id::text, tokens_at_trigger, outcome, reason, tokens_freed, settings, created_at "
        "FROM support.context_decisions WHERE conversation_id = %s ORDER BY number",
        (conversation_id,),
    )
