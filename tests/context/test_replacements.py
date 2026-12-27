"""The record of decisions and replacements, against Postgres."""

import pytest
from psycopg import errors

from telco import conversations, db
from telco.context import replacements
from telco.context.elision import ELIDED, NOT_WORTHWHILE, Elision
from telco.ids import new_id

SETTINGS = {"trigger_tokens": 1000}


async def conversation(turns: int) -> tuple[str, list[str]]:
    conversation_id = new_id()
    await conversations.create(conversation_id)
    turn_ids = []
    for at in range(turns):
        turn, _ = await conversations.create_turn(
            turn_id=new_id(), conversation_id=conversation_id, origin="customer", idempotency_key=f"key-{at}", text="hello"
        )
        turn_ids.append(str(turn["turn_id"]))
    return conversation_id, turn_ids


def replacement(turn_id: str, call: str = "call-0", marker: str = "removed") -> dict:
    return {
        "target_turn_id": turn_id, "target_tool_call_id": call, "tool": "get_lines", "replaced_with": {"elided": True, "message": marker},
        "rule_version": 1, "characters_before": 2000, "characters_after": 40,
    }  # fmt: skip


def decision(*replaced: dict, outcome: str = ELIDED) -> dict:
    return {"outcome": outcome, "tokens_at_trigger": 1200, "tokens_freed": 900 if replaced else 0, "replacements": list(replaced)}


async def test_a_decision_and_its_replacements_are_saved_and_read_back(seeded):
    conversation_id, (first, second, third) = await conversation(3)
    assert await replacements.of(conversation_id) == []

    made = decision(replacement(first), replacement(second))
    assert await replacements.record(conversation_id=conversation_id, turn_id=third, decision=made, settings=SETTINGS) is True

    (saved,) = await replacements.decisions(conversation_id)
    assert (saved["number"], saved["turn_id"], saved["outcome"], saved["tokens_at_trigger"], saved["tokens_freed"]) == (1, third, ELIDED, 1200, 900)
    assert saved["settings"] == SETTINGS and saved["decision_id"] == replacements.decision_id(third)

    read = await replacements.of(conversation_id)
    assert {row["target_turn_id"] for row in read} == {first, second}
    for row in read:
        assert row["kind"] == "elision" and row["decision_number"] == 1 and row["decision_turn_id"] == third
        # Everything the service gave is read back as it was given, so the service can be handed these rows.
        given = replacement(row["target_turn_id"])
        assert {key: row[key] for key in given} == given


async def test_saving_a_turn_s_decision_twice_keeps_the_first(seeded):
    conversation_id, (first, second, third) = await conversation(3)
    assert await replacements.record(conversation_id=conversation_id, turn_id=third, decision=decision(replacement(first)), settings=SETTINGS)
    # The step runs again and, seeing the first result already replaced, decides something else.
    again = decision(replacement(second, marker="other"))
    assert await replacements.record(conversation_id=conversation_id, turn_id=third, decision=again, settings=SETTINGS) is False

    assert len(await replacements.decisions(conversation_id)) == 1
    assert [row["target_turn_id"] for row in await replacements.of(conversation_id)] == [first]


async def test_a_decision_that_replaced_nothing_is_still_on_record(seeded):
    conversation_id, (first,) = await conversation(1)
    await replacements.record(conversation_id=conversation_id, turn_id=first, decision=decision(outcome=NOT_WORTHWHILE), settings=SETTINGS)
    (saved,) = await replacements.decisions(conversation_id)
    assert saved["outcome"] == NOT_WORTHWHILE and saved["tokens_freed"] == 0
    assert await replacements.of(conversation_id) == []


async def test_decisions_are_numbered_within_their_conversation(seeded):
    conversation_id, (first, second, third, fourth) = await conversation(4)
    other_id, (other_turn,) = await conversation(1)
    await replacements.record(conversation_id=conversation_id, turn_id=third, decision=decision(replacement(first)), settings=SETTINGS)
    await replacements.record(conversation_id=other_id, turn_id=other_turn, decision=decision(outcome=NOT_WORTHWHILE), settings=SETTINGS)
    await replacements.record(conversation_id=conversation_id, turn_id=fourth, decision=decision(replacement(second)), settings=SETTINGS)

    assert [row["number"] for row in await replacements.decisions(conversation_id)] == [1, 2]
    assert [row["number"] for row in await replacements.decisions(other_id)] == [1]
    assert [(row["decision_number"], row["target_turn_id"]) for row in await replacements.of(conversation_id)] == [(1, first), (2, second)]


async def test_the_replacements_in_force_at_an_earlier_turn(seeded):
    conversation_id, (first, second, third, fourth, fifth) = await conversation(5)
    await replacements.record(conversation_id=conversation_id, turn_id=third, decision=decision(replacement(first)), settings=SETTINGS)
    await replacements.record(conversation_id=conversation_id, turn_id=fifth, decision=decision(replacement(second)), settings=SETTINGS)

    async def targets(turn_id: str) -> list[str]:
        return [row["target_turn_id"] for row in await replacements.of(conversation_id, as_of_turn=turn_id)]

    assert await targets(second) == []  # before any decision: the model saw everything whole
    assert await targets(third) == [first]  # the turn that decided already saw its effect
    assert await targets(fourth) == [first]
    assert await targets(fifth) == [first, second]


async def test_a_result_is_replaced_once_and_a_failed_save_leaves_nothing(seeded):
    conversation_id, (first, second, third) = await conversation(3)
    await replacements.record(conversation_id=conversation_id, turn_id=second, decision=decision(replacement(first)), settings=SETTINGS)
    with pytest.raises(errors.UniqueViolation):
        clash = decision(replacement(second), replacement(first))
        await replacements.record(conversation_id=conversation_id, turn_id=third, decision=clash, settings=SETTINGS)
    # The whole of the second decision was rolled back: no row for it, and no replacement of the second turn's result.
    assert len(await replacements.decisions(conversation_id)) == 1
    assert [row["target_turn_id"] for row in await replacements.of(conversation_id)] == [first]


async def test_the_saved_rows_build_the_view_the_service_builds(seeded):
    conversation_id, (first, second) = await conversation(2)
    result = {"part_kind": "tool-return", "tool_name": "get_lines", "tool_call_id": "call-0", "content": {"rows": "x" * 2000}}
    turns = [{"turn_id": first, "messages": [{"kind": "request", "parts": [result]}]}]
    made = decision(replacement(first))
    await replacements.record(conversation_id=conversation_id, turn_id=second, decision=made, settings=SETTINGS)

    view = Elision.view(turns, await replacements.of(conversation_id))
    assert view == Elision.view(turns, made["replacements"])
    assert view[0]["parts"][0]["content"] == {"elided": True, "message": "removed"}


async def test_resetting_the_data_empties_both_tables(seeded):
    conversation_id, (first,) = await conversation(1)
    await replacements.record(conversation_id=conversation_id, turn_id=first, decision=decision(replacement(first)), settings=SETTINGS)
    from telco import seed

    await seed.seed(reset=True)
    assert await db.query("SELECT 1 FROM support.context_decisions") == []
    assert await db.query("SELECT 1 FROM support.context_replacements") == []
