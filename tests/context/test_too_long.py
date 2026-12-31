"""The hard limit in a real worker: a conversation too long to send is handed to a person, and no model is called.

The limit is set low. As the scripted model counts them, the conversation
below is about 1,200 tokens after its first turn and 2,100 after its second.
"""

import json

import pytest

from telco import conversations
from telco.agent.tools import TRANSFER_MESSAGE
from telco.context import replacements, summaries
from tests.agent.helpers import Chat, saved_messages, types
from tests.context.test_compacted_turns import considered
from tests.payments.helpers import result, step_names

REASON = "The conversation is too long to continue here."


def limits(trigger: int, handoff: int) -> dict:
    return {"COMPACTION_LIMITS": json.dumps({"default": {"trigger_tokens": trigger, "handoff_tokens": handoff}}), "COMPACTION_KEEP_RECENT_TURNS": 1}


@pytest.fixture(scope="module", autouse=True)
def restored(stack):
    yield
    stack["workers"].restart()


async def test_a_turn_that_starts_over_the_hard_limit_calls_no_model_and_hands_off(api, control, workers):
    workers.restart(**limits(trigger=100000, handoff=1500))  # the limit for a summary is out of reach, so none is asked for
    chat = await Chat.start(api)
    first, second = await chat.say("My customer ID is C1001. What plan am I on?"), await chat.say("What bills do I have?")
    assert (first["status"], second["status"]) == ("completed", "completed")  # the first began at nothing, the second at 1,200

    third = await chat.say("What plan am I on?")
    assert (third["status"], third["reason"], third["reply"]) == ("stopped", "conversation_too_long", TRANSFER_MESSAGE)
    assert third["usage"]["model_calls"] == 0 and third["usage"]["tool_calls"] == 0
    await result(control, third["turn_id"])
    # No model call. Its end considers a summary, from the size that stopped it.
    assert await step_names(third["turn_id"]) == ["begin_turn", "transfer_to_human_agents", "finish_turn", "consider_compaction"]
    weighed = await considered(control, third)
    assert (weighed["outcome"], weighed["why"]) == ("nothing", "not_needed") and weighed["tokens"] >= 1500
    # The customer sees the turn start, the transfer and the turn end.
    seen = await chat.events(third["turn_id"])
    assert types(seen) == ["turn_start", "handoff", "turn_end"] and seen[1]["data"]["message"] == TRANSFER_MESSAGE
    (handoff,) = await conversations.handoffs(chat.id)
    assert (str(handoff["turn_id"]), handoff["reason"], handoff["customer_id"]) == (third["turn_id"], REASON, "C1001")
    assert [each["reason"] for each in (await chat.view())["handoffs"]] == [REASON]
    # What they said is saved, with a note of what happened, and no decision was taken about shortening.
    saved = await saved_messages(third["turn_id"])
    assert "What plan am I on?" in saved and REASON in saved
    assert await replacements.decisions(chat.id) == []

    # No model answered, so the size is what it was: every later turn ends the same way, each with its own handoff.
    fourth = await chat.say("hello?")
    assert (fourth["status"], fourth["reason"], fourth["reply"]) == ("stopped", "conversation_too_long", TRANSFER_MESSAGE)
    assert [str(each["turn_id"]) for each in await conversations.handoffs(chat.id)] == [third["turn_id"], fourth["turn_id"]]


async def test_a_summary_that_was_on_its_way_lets_the_conversation_carry_on(api, control, workers):
    workers.restart(**limits(trigger=1500, handoff=2000))
    chat = await Chat.start(api)
    first, second = await chat.say("My customer ID is C1001. What plan am I on?"), await chat.say("What bills do I have?")
    # The second turn ended over both limits. Its end asked for a summary, and the job finishes.
    assert (await result(control, summaries.decision_id(second["turn_id"])))["outcome"] == "compacted"

    third = await chat.say("recount")
    # The count is of the conversation before the summary, so it is not held against this turn.
    assert third["status"] == "completed" and "Summary: Turns 1 to 1 were summarised." in third["reply"]
    assert (await chat.view())["handoffs"] == []


async def test_a_turn_handed_off_asks_for_a_summary_and_the_conversation_carries_on_once_it_is_written(api, control, workers):
    workers.restart(**limits(trigger=100000, handoff=100000))  # no summary is asked for while the conversation grows
    chat = await Chat.start(api)
    first, second = await chat.say("My customer ID is C1001. What plan am I on?"), await chat.say("What bills do I have?")
    await result(control, second["turn_id"])
    assert await replacements.decisions(chat.id) == []

    # The conversation is now over the hard limit and no summary is on its way.
    workers.restart(**limits(trigger=1500, handoff=2000))
    third = await chat.say("What plan am I on?")
    assert (third["status"], third["reason"]) == ("stopped", "conversation_too_long")
    await result(control, third["turn_id"])
    # The turn was handed off, and its end asked for a summary of the turns before the recent one.
    asked = await considered(control, third)
    assert asked["outcome"] == "wanted" and asked["job"]["through_turn_id"] == second["turn_id"] and asked["job"]["tokens_at_trigger"] >= 2000
    assert (await result(control, summaries.decision_id(third["turn_id"])))["outcome"] == "compacted"

    # The next turn is sent that summary and is answered.
    fourth = await chat.say("recount")
    assert fourth["status"] == "completed" and "Summary: Turns 1 to 2 were summarised." in fourth["reply"]
    assert len(await conversations.handoffs(chat.id)) == 1
