"""Elision in a real worker: a long conversation is sent to the model shortened, and saved whole.

The model is the scripted one. It reports the size of what it is sent, and
two words make it say what it saw: "recount" and "recall". The limits are set
low, so a conversation of a few messages reaches them.
"""

import json

import pytest

from telco.context import replacements
from tests.agent.helpers import MANUAL_URL, Chat, saved_messages, tool_calls

# The first three turns below add up to about 3,500 tokens as the scripted model counts them, and the first two to
# about 1,700. So the first decision is taken at the start of the fourth turn.
LIMITS = {"default": {"trigger_tokens": 2500, "min_freed_tokens": 100}}


@pytest.fixture(scope="module", autouse=True)
def low_limits(stack):
    """A worker that shortens a conversation after a few messages and keeps no recent result whole."""
    stack["workers"].restart(ELISION_LIMITS=json.dumps(LIMITS), ELISION_KEEP_RECENT_RESULTS=0)
    yield
    stack["workers"].restart()


async def three_turns(api) -> tuple[Chat, list[dict]]:
    chat = await Chat.start(api)
    turns = [
        await chat.say("My customer ID is C1001. What plan am I on?"),
        await chat.say("What bills do I have?"),
        await chat.say("look up: mobile data is not working"),
    ]
    assert [turn["status"] for turn in turns] == ["completed"] * 3
    assert tool_calls(await chat.events()) == ["identify_customer", "get_lines", "get_bills", "search_manual"]
    return chat, turns


async def test_old_tool_results_are_sent_as_markers_and_saved_whole(api, knowledge):
    chat, (first, second, third) = await three_turns(api)
    # Under the limit so far: nothing decided, nothing replaced.
    assert await replacements.decisions(chat.id) == []

    fourth = await chat.say("recount")
    # The model was sent the three long results as markers. Who the customer is was never replaced.
    assert fourth["reply"] == "Tool results I was sent whole: 1. Sent as markers: 3."

    (decision,) = await replacements.decisions(chat.id)
    assert (decision["number"], decision["turn_id"], decision["outcome"]) == (1, fourth["turn_id"], "elided")
    assert decision["tokens_at_trigger"] >= 2500 and decision["tokens_freed"] >= 100
    assert decision["settings"]["trigger_tokens"] == 2500 and decision["settings"]["keep_recent_results"] == 0
    replaced = await replacements.of(chat.id)
    assert sorted((row["tool"], row["target_turn_id"]) for row in replaced) == sorted(
        [("get_lines", first["turn_id"]), ("get_bills", second["turn_id"]), ("search_manual", third["turn_id"])]
    )
    # The search keeps its markers and headings, so the model still knows what was found.
    search = next(row for row in replaced if row["tool"] == "search_manual")
    kept = {section["ref"] for section in search["replaced_with"]["sections"]}
    assert {reference["ref"] for reference in third["references"]} <= kept and "results" not in search["replaced_with"]
    assert search["characters_after"] < search["characters_before"] / 4

    # What is saved is whole: the real results, and no marker anywhere.
    saved = "".join([await saved_messages(turn["turn_id"]) for turn in (first, second, third, fourth)])
    assert '"elided"' not in saved and "555-123-2001" in saved and "B1001" in saved and '"text"' in saved

    # The conversation is now well under the limit, so the next turn decides nothing and sends the same markers.
    fifth = await chat.say("recount")
    assert fifth["reply"] == "Tool results I was sent whole: 1. Sent as markers: 3."
    assert len(await replacements.decisions(chat.id)) == 1


async def test_a_section_whose_text_was_removed_can_still_be_cited(api, knowledge):
    chat, (_, _, third) = await three_turns(api)
    cited = third["references"][0]
    await chat.say("recount")  # the turn that replaces the search result
    assert "search_manual" in [row["tool"] for row in await replacements.of(chat.id)]

    turn = await chat.say(f"recall {cited['ref']}")
    # The reference is accepted and linked, and carries the section's text, from the saved result.
    assert turn["status"] == "completed" and tool_calls(await chat.events(turn["turn_id"])) == []
    assert MANUAL_URL in turn["reply"] and f"[{cited['ref']}]" not in turn["reply"]
    assert turn["references"] == [cited] and cited["text"]

    # A section no search ever returned is still refused, as before: the reply is sent back until the turn gives up.
    refused = await chat.say("recall S999")
    assert refused["status"] == "failed" and refused["references"] == [] and MANUAL_URL not in refused["reply"]


async def test_a_second_decision_adds_to_the_first(api, knowledge):
    chat, (first, second, third) = await three_turns(api)
    await chat.say("recount")
    before = await replacements.of(chat.id)
    assert len(before) == 3

    # Two more long results, each of which takes the conversation over the limit again.
    again = [await chat.say("look up: picture messages will not send"), await chat.say("What plan am I on?")]
    last = await chat.say("recount")
    assert last["reply"] == "Tool results I was sent whole: 1. Sent as markers: 5."

    # Each of the two results was long enough to take the conversation over the limit by itself, so each was
    # replaced at the start of the turn after it.
    assert [(row["number"], row["outcome"], row["turn_id"]) for row in await replacements.decisions(chat.id)] == [
        (1, "elided", before[0]["decision_turn_id"]), (2, "elided", again[1]["turn_id"]), (3, "elided", last["turn_id"]),
    ]  # fmt: skip
    after = await replacements.of(chat.id)
    # The first decision's rows are as they were; the new ones are for the two new results.
    assert after[:3] == before
    assert [(row["decision_number"], row["tool"], row["target_turn_id"]) for row in after[3:]] == [
        (2, "search_manual", again[0]["turn_id"]), (3, "get_lines", again[1]["turn_id"]),
    ]  # fmt: skip

    # What the model was sent at an earlier turn can be rebuilt: nothing was replaced when the third turn ran.
    assert await replacements.of(chat.id, as_of_turn=third["turn_id"]) == []
    assert len(await replacements.of(chat.id, as_of_turn=again[0]["turn_id"])) == 3
