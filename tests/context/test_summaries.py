"""The record of summaries, against Postgres."""

import asyncio

from telco.context import replacements, summaries
from telco.context.compaction import COMPACTED, FAILED
from telco.context.elision import ELIDED
from tests.context.test_replacements import conversation, decision, replacement

SETTINGS = {"trigger_tokens": 1000, "keep_recent_turns": 1}
SUMMARY = {"customer": {"identified": True}, "current_state": "Waiting for the customer."}


async def save(conversation_id: str, turn_id: str, through: str, **changes) -> bool:
    values = {
        "summary": SUMMARY, "version": 1, "characters_before": 9000, "characters_after": 80, "tokens_at_trigger": 1200, "settings": SETTINGS,
    }  # fmt: skip
    return await summaries.save(conversation_id=conversation_id, turn_id=turn_id, through_turn_id=through, **{**values, **changes})


async def test_a_summary_is_saved_with_its_decision_and_read_back(seeded):
    conversation_id, (first, second, third) = await conversation(3)
    assert await summaries.newest(conversation_id) is None

    assert await save(conversation_id, third, second) is True

    (made,) = await replacements.decisions(conversation_id)
    assert (made["number"], made["kind"], made["turn_id"], made["outcome"], made["reason"]) == (1, "compaction", third, COMPACTED, None)
    assert made["decision_id"] == summaries.decision_id(third) and made["tokens_at_trigger"] == 1200 and made["settings"] == SETTINGS
    assert made["tokens_freed"] is None  # not estimated for a summary

    newest = await summaries.newest(conversation_id)
    assert (newest["decision_id"], newest["turn_id"], newest["through_turn_id"]) == (summaries.decision_id(third), third, second)
    assert newest["summary"] == SUMMARY and newest["version"] == 1
    assert (newest["characters_before"], newest["characters_after"]) == (9000, 80)
    assert await summaries.get(summaries.decision_id(third)) == newest


async def test_saving_a_turn_s_summary_twice_keeps_the_first(seeded):
    conversation_id, (first, second, third) = await conversation(3)
    assert await save(conversation_id, third, first)
    assert await save(conversation_id, third, second, summary={**SUMMARY, "current_state": "Other."}) is False
    # And a job cannot be recorded as both finished and failed.
    assert await summaries.fail(conversation_id=conversation_id, turn_id=third, tokens_at_trigger=1200, reason="late", settings=SETTINGS) is False

    assert len(await replacements.decisions(conversation_id)) == 1
    newest = await summaries.newest(conversation_id)
    assert newest["through_turn_id"] == first and newest["summary"] == SUMMARY


async def test_a_failed_job_is_on_record_with_its_reason_and_leaves_no_summary(seeded):
    conversation_id, (first, second) = await conversation(2)
    assert await summaries.fail(conversation_id=conversation_id, turn_id=second, tokens_at_trigger=1500, reason="TimeoutError: too slow", settings=SETTINGS)

    (made,) = await replacements.decisions(conversation_id)
    assert (made["kind"], made["outcome"], made["reason"], made["tokens_at_trigger"]) == ("compaction", FAILED, "TimeoutError: too slow", 1500)
    assert await summaries.newest(conversation_id) is None
    assert await summaries.get(summaries.decision_id(second)) is None
    assert await summaries.get(None) is None


async def test_one_turn_may_have_an_elision_decision_and_a_summary(seeded):
    """Elision decides at a turn's start; the same turn's end may ask for a summary."""
    conversation_id, (first, second, third) = await conversation(3)
    assert await replacements.record(conversation_id=conversation_id, turn_id=third, decision=decision(replacement(first)), settings=SETTINGS)
    assert await save(conversation_id, third, second)

    made = await replacements.decisions(conversation_id)
    assert [(each["number"], each["kind"], each["outcome"], each["turn_id"]) for each in made] == [
        (1, "elision", ELIDED, third), (2, "compaction", COMPACTED, third),
    ]  # fmt: skip
    assert made[0]["decision_id"] != made[1]["decision_id"]
    # Each reader sees its own kind only: a summary is not a replaced tool result.
    assert [(row["kind"], row["target_turn_id"]) for row in await replacements.of(conversation_id)] == [("elision", first)]
    assert (await summaries.newest(conversation_id))["through_turn_id"] == second
    view = await replacements.view(conversation_id)
    assert [(each["kind"], len(each["replacements"])) for each in view] == [("elision", 1), ("compaction", 0)]


async def test_the_newest_summary_is_the_last_one_saved_and_a_later_failure_does_not_hide_it(seeded):
    conversation_id, (first, second, third, fourth, fifth) = await conversation(5)
    await save(conversation_id, third, first)
    await save(conversation_id, fourth, second, summary={**SUMMARY, "current_state": "Later."})
    await summaries.fail(conversation_id=conversation_id, turn_id=fifth, tokens_at_trigger=1300, reason="broken", settings=SETTINGS)

    newest = await summaries.newest(conversation_id)
    assert (newest["number"], newest["through_turn_id"], newest["summary"]["current_state"]) == (2, second, "Later.")
    # The first summary is still there, as it was saved: a turn that was sent it can be shown again.
    assert (await summaries.get(summaries.decision_id(third)))["summary"] == SUMMARY
    other_id, _ = await conversation(1)
    assert await summaries.newest(other_id) is None


async def test_a_turn_s_start_and_a_job_s_end_saving_at_once_both_get_a_number(seeded):
    """Decisions are numbered as they are saved. Two savers at the same moment must not take the same number."""
    conversation_id, turns = await conversation(12)
    await asyncio.gather(
        *[replacements.record(conversation_id=conversation_id, turn_id=turn, decision=decision(), settings=SETTINGS) for turn in turns[:6]],
        *[save(conversation_id, turn, turns[0]) for turn in turns[6:]],
    )
    assert sorted(each["number"] for each in await replacements.decisions(conversation_id)) == list(range(1, 13))


async def test_the_summary_a_turn_is_sent_is_chosen_once_when_it_begins(seeded):
    from telco import conversations

    conversation_id, (first, second, third) = await conversation(3)
    await save(conversation_id, first, first)
    await save(conversation_id, second, second)

    began = await conversations.begin_turn(third, "a-model", summaries.decision_id(first))
    assert began["status"] == "running" and str(began["compaction_id"]) == summaries.decision_id(first)
    # The step that begins a turn can run twice. The second run changes nothing, and reads what the first chose.
    again = await conversations.begin_turn(third, "a-model", summaries.decision_id(second))
    assert str(again["compaction_id"]) == summaries.decision_id(first)
    # A turn sent no summary says so.
    assert (await conversations.begin_turn(second, "a-model"))["compaction_id"] is None
