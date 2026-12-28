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

ELISION = "elision"

_COLUMNS = (
    "r.replacement_id::text, r.decision_id::text, d.number AS decision_number, d.turn_id::text AS decision_turn_id, r.kind, "
    "r.target_turn_id::text, r.target_tool_call_id, r.tool, r.replaced_with, r.rule_version, r.characters_before, r.characters_after"
)


def decision_id(turn_id: str) -> str:
    """A turn takes at most one decision, so the turn's ID gives the decision's."""
    return child_id(turn_id, "context-decision")


async def record(*, conversation_id: str, turn_id: str, decision: dict[str, Any], settings: dict[str, Any]) -> bool:
    """Save a decision and its replacements in one transaction. False if this turn's decision was already saved.

    ``decision`` is what ``Elision.plan`` returns. Calling this twice for one
    turn saves the first call's decision and nothing of the second, so a step
    that runs again cannot add to a decision that is already on record.
    """
    this = decision_id(turn_id)
    async with db.transaction() as conn:
        saved = await db.fetch_one(
            conn,
            "INSERT INTO support.context_decisions "
            "(decision_id, conversation_id, number, turn_id, tokens_at_trigger, outcome, tokens_freed, settings) "
            "SELECT %s, %s, coalesce(max(number), 0) + 1, %s, %s, %s, %s, %s FROM support.context_decisions WHERE conversation_id = %s "
            "ON CONFLICT (decision_id) DO NOTHING RETURNING decision_id",
            (this, conversation_id, turn_id, decision["tokens_at_trigger"], decision["outcome"], decision["tokens_freed"],
             Jsonb(settings), conversation_id),
        )  # fmt: skip
        if saved is None:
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
    """A conversation's replacements, in the order they were decided.

    With ``as_of_turn``, only those decided at or before the start of that
    turn: what was in force when that turn's model calls were made.
    """
    sql = (
        f"SELECT {_COLUMNS} FROM support.context_replacements r JOIN support.context_decisions d USING (decision_id) "
        "WHERE r.conversation_id = %s"
    )
    params: list[Any] = [conversation_id]
    if as_of_turn is not None:
        # Turns are ordered as the history is: by when they were created, then by ID.
        sql += (
            " AND (SELECT (t.created_at, t.turn_id) FROM support.turns t WHERE t.turn_id = d.turn_id)"
            " <= (SELECT (t.created_at, t.turn_id) FROM support.turns t WHERE t.turn_id = %s)"
        )
        params.append(as_of_turn)
    return await db.query(sql + " ORDER BY d.number, r.replacement_id", params)


async def view(conversation_id: str) -> list[dict[str, Any]]:
    """A conversation's decisions with the results each replaced, oldest first, as plain data for a reader outside this process."""
    replaced = await of(conversation_id)
    return [
        {
            "number": decision["number"], "turn_id": decision["turn_id"], "outcome": decision["outcome"],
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
    """Every decision taken in a conversation, oldest first, including those that replaced nothing."""
    return await db.query(
        "SELECT decision_id::text, number, turn_id::text, tokens_at_trigger, outcome, tokens_freed, settings, created_at "
        "FROM support.context_decisions WHERE conversation_id = %s ORDER BY number",
        (conversation_id,),
    )
