"""Compaction in a real worker: a long conversation's older turns are sent to the model as a summary, and saved whole.

The models are the scripted ones. The one that answers says what it was sent
when asked to "recount", and the one that writes summaries says which turns
it read. The limit is set low and one recent turn is kept whole, so a
conversation of two messages reaches it.

As the scripted model counts them, the conversation below is about 1,200
tokens after its first turn and 2,100 after its second, and about 1,100 once
its first turn is sent as a summary.
"""

import asyncio
import json

import pytest

from telco import cli, db
from telco.context import replacements, summaries
from tests.agent.helpers import MANUAL_URL, Chat, saved_messages, tool_calls
from tests.payments.helpers import result, workflow_row

ENV = {
    "COMPACTION_LIMITS": json.dumps({"default": {"trigger_tokens": 1500, "handoff_tokens": 900000}}),
    "COMPACTION_KEEP_RECENT_TURNS": 1,
    "FAKE_SLOW_SECONDS": 2,
}
WHOLE = "Tool results I was sent whole: {whole}. Sent as markers: {markers}."
SUMMARISED = WHOLE + " Summary: Turns {first} to {last} were summarised. Customer messages after it: {after}."


@pytest.fixture(scope="module", autouse=True)
def low_limits(stack):
    """A worker that asks for a summary after two messages and keeps one recent turn whole."""
    stack["workers"].restart(**ENV)
    yield
    stack["workers"].restart()


async def say(chat: Chat, control, text: str) -> dict:
    """Send a message and return the turn once its workflow has ended: the reply is saved, and a summary asked for if one is due."""
    turn = await chat.say(text)
    await result(control, turn["turn_id"])
    return turn


async def considered(control, turn: dict) -> dict:
    """What the end of a turn decided about a summary."""
    steps = await control.dbos.list_workflow_steps_async(turn["turn_id"])
    return next(step["output"] for step in steps if step["function_name"] == "consider_compaction")


async def summary_job(control, turn: dict) -> dict:
    """Wait for the job the end of this turn asked for, and return what it returned."""
    return await result(control, summaries.decision_id(turn["turn_id"]))


async def shown(api, chat: Chat) -> str:
    """What `make show what=conversation` prints for this conversation."""
    with cli.console.capture() as printed:
        await cli.show(api, "conversation", chat.id)
    return printed.get()


async def sent_summary(turn: dict) -> str | None:
    """Which summary a turn was sent, from its own row."""
    return (await db.query_one("SELECT compaction_id::text FROM support.turns WHERE turn_id = %s", (turn["turn_id"],)))["compaction_id"]


async def two_turns(chat: Chat, control, first: str = "My customer ID is C1001. What plan am I on?") -> tuple[dict, dict]:
    """Two turns that take the conversation over the limit, so the end of the second asks for a summary of the first."""
    one, two = await say(chat, control, first), await say(chat, control, "What bills do I have?")
    assert (await considered(control, one))["outcome"] == "nothing"  # one turn: over the limit or not, it is the recent one
    asked = await considered(control, two)
    assert asked["outcome"] == "wanted" and asked["job"]["through_turn_id"] == one["turn_id"] and asked["job"]["tokens_at_trigger"] >= 1500
    return one, two


async def test_a_long_conversation_is_sent_as_a_summary_and_its_recent_turns_and_saved_whole(api, control):
    chat = await Chat.start(api)
    first, second = await two_turns(chat, control)
    assert await sent_summary(first) is None and await sent_summary(second) is None
    assert await summary_job(control, second) == {
        "outcome": "compacted", "decision_id": summaries.decision_id(second["turn_id"]), "through_turn_id": first["turn_id"],
    }  # fmt: skip

    third = await say(chat, control, "recount")
    # The first turn's two results are gone from what the model was sent, and its summary is there instead. The
    # second turn is whole: its message and its one result.
    assert third["reply"] == SUMMARISED.format(whole=1, markers=0, first=1, last=1, after=2)
    assert await sent_summary(third) == summaries.decision_id(second["turn_id"])
    # The conversation is now under the limit, so no second summary is asked for.
    assert (await considered(control, third))["outcome"] == "nothing"
    assert await workflow_row(summaries.decision_id(third["turn_id"])) is None

    # Who the customer is reached the model through the summary: it reads the account without asking again.
    fourth = await say(chat, control, "What plan am I on?")
    assert fourth["status"] == "completed" and tool_calls(await chat.events(fourth["turn_id"])) == ["get_lines"]

    # What is saved is whole, and no summary is among the saved messages.
    saved = "".join([await saved_messages(turn["turn_id"]) for turn in (first, second, third, fourth)])
    assert "identify_customer" in saved and "B1001" in saved and "This is a summary of the earlier part" not in saved
    # The fourth turn read the account again, which took the conversation over the limit again: its end asked for the
    # next summary, which may or may not be finished by now. The first decision is the one looked at here.
    made = (await replacements.decisions(chat.id))[0]
    assert (made["kind"], made["outcome"], made["turn_id"]) == ("compaction", "compacted", second["turn_id"])
    assert made["settings"]["trigger_tokens"] == 1500 and made["settings"]["keep_recent_turns"] == 1

    # The conversation's view holds the same: the decision with the summary as it was written, and which turns were sent it.
    view = await chat.view()
    seen = view["context_decisions"][0]
    assert (seen["decision_id"], seen["kind"], seen["outcome"]) == (summaries.decision_id(second["turn_id"]), "compaction", "compacted")
    assert seen["summary"]["through_turn_id"] == first["turn_id"] and seen["summary"]["fields"]["customer"]["customer_id"] == "C1001"
    assert seen["summary"]["characters_before"] > seen["summary"]["characters_after"] > 0 and seen["replacements"] == []
    assert [turn["compaction_id"] for turn in view["turns"]] == [None, None, seen["decision_id"], seen["decision_id"]]
    printed = await shown(api, chat)
    assert f"context decision 1 (compaction) at turn {second['turn_id'][:8]}: compacted" in printed
    assert f"turns up to {first['turn_id'][:8]} summarised" in printed and '"current_state": "Turns 1 to 1 were summarised."' in printed


SLOW_SUMMARY = "My customer ID is C1001. summary-slow. What plan am I on?"  # the job that reads this turn takes two seconds


async def test_a_turn_that_starts_while_the_job_is_unfinished_is_sent_everything_and_asks_for_no_second_job(api, control):
    chat = await Chat.start(api)
    # Nothing here waits between the messages: the third turn must begin and end while the job is still running.
    first, second, third = await chat.say(SLOW_SUMMARY), await chat.say("What bills do I have?"), await chat.say("recount")
    await result(control, third["turn_id"])
    # The job has left no decision yet. The view says that one is on its way, from DBOS's record of it.
    view = await chat.view()
    assert view["context_decisions"] == [] and view["summary_job"]["turn_id"] == second["turn_id"]
    assert view["summary_job"]["job_id"] == summaries.decision_id(second["turn_id"]) and view["summary_job"]["status"] in ("queued", "running")
    assert f"summary job {view['summary_job']['status']}, asked for at the end of turn {second['turn_id'][:8]}" in await shown(api, chat)
    assert (await workflow_row(summaries.decision_id(second["turn_id"])))["status"] in ("ENQUEUED", "PENDING")

    assert third["reply"] == WHOLE.format(whole=3, markers=0) and await sent_summary(third) is None
    # The end of this turn wanted a summary too. DBOS refused it: the conversation already has a job.
    assert (await considered(control, third))["outcome"] == "wanted"
    assert await workflow_row(summaries.decision_id(third["turn_id"])) is None

    assert (await summary_job(control, second))["outcome"] == "compacted"
    fourth = await say(chat, control, "recount")
    assert fourth["reply"] == SUMMARISED.format(whole=1, markers=0, first=1, last=1, after=3)
    assert await sent_summary(fourth) == summaries.decision_id(second["turn_id"])
    assert len(await replacements.decisions(chat.id)) == 1
    assert (await chat.view())["summary_job"] is None


async def test_a_job_that_finishes_during_a_turn_leaves_that_turn_alone_and_its_end_asks_for_nothing(api, control):
    chat = await Chat.start(api)
    first, second = await chat.say(SLOW_SUMMARY), await chat.say("What bills do I have?")
    third = await say(chat, control, "slow drip")  # takes twice as long as the job, which ends in the middle of it
    assert third["status"] == "completed" and await sent_summary(third) is None
    assert (await workflow_row(summaries.decision_id(second["turn_id"])))["status"] == "SUCCESS"

    # Over the limit, and no job is unfinished. But the summary just written has not been sent to any turn yet.
    asked = await considered(control, third)
    assert (asked["outcome"], asked["why"]) == ("nothing", "a_newer_summary_is_not_in_use_yet") and asked["tokens"] >= 1500
    assert await workflow_row(summaries.decision_id(third["turn_id"])) is None

    fourth = await say(chat, control, "recount")
    assert fourth["reply"] == SUMMARISED.format(whole=1, markers=0, first=1, last=1, after=3)
    assert len(await replacements.decisions(chat.id)) == 1


async def test_a_failed_job_is_on_record_the_turns_carry_on_and_the_next_end_asks_again(api, control, workers):
    chat = await Chat.start(api)
    first, second = await two_turns(chat, control, "My customer ID is C1001. summary-fails. What plan am I on?")
    assert (await summary_job(control, second))["outcome"] == "failed"

    third = await say(chat, control, "recount")
    assert third["status"] == "completed" and third["reply"] == WHOLE.format(whole=3, markers=0)
    # No count and no cap: the next turn to end over the limit asks again, and that job fails for the same reason.
    assert (await summary_job(control, third))["outcome"] == "failed"

    made = await replacements.decisions(chat.id)
    assert [(each["kind"], each["outcome"], each["turn_id"]) for each in made] == [
        ("compaction", "failed", second["turn_id"]), ("compaction", "failed", third["turn_id"]),
    ]  # fmt: skip
    assert all(each["reason"].startswith("UnexpectedModelBehavior") for each in made)
    assert await summaries.newest(chat.id) is None
    assert workers.current.output().count("compacting the conversation failed") >= 2
    # A person reading the conversation sees each failure and why, and that no turn was sent a summary.
    view = await chat.view()
    assert [(each["outcome"], each["summary"]) for each in view["context_decisions"]] == [("failed", None), ("failed", None)]
    assert all(each["reason"].startswith("UnexpectedModelBehavior") for each in view["context_decisions"])
    assert all(turn["compaction_id"] is None for turn in view["turns"]) and view["summary_job"] is None
    assert (await shown(api, chat)).count("failed, at") == 2 and "UnexpectedModelBehavior" in await shown(api, chat)
    assert (await say(chat, control, "What plan am I on?"))["status"] == "completed"


async def test_a_second_summary_is_written_from_the_first_and_replaces_it(api, control, knowledge):
    chat = await Chat.start(api)
    first, second = await two_turns(chat, control)
    await summary_job(control, second)
    third = await say(chat, control, "recount")

    fourth = await say(chat, control, "look up: mobile data is not working")  # a long result: over the limit again
    asked = (await considered(control, fourth))["job"]
    assert (asked["through_turn_id"], asked["previous_compaction_id"]) == (third["turn_id"], summaries.decision_id(second["turn_id"]))
    await summary_job(control, fourth)

    newest = await summaries.newest(chat.id)
    # The job read the first summary and turns 2 and 3, not turn 1 again. Who the customer is came through the first.
    assert newest["summary"]["current_state"] == "Turns 2 to 3 were summarised."
    assert newest["summary"]["established_facts"] == [{"claim": "An earlier summary covered turns 1 to 1.", "turn": 1}]
    assert newest["summary"]["customer"] == {"identified": True, "customer_id": "C1001", "name": None}

    fifth = await say(chat, control, "recount")
    # One summary is sent, the new one, and after it only the turn with the search and this one.
    assert fifth["reply"] == SUMMARISED.format(whole=1, markers=0, first=2, last=3, after=2)
    assert await sent_summary(fifth) == newest["decision_id"]
    assert (await summaries.get(summaries.decision_id(second["turn_id"])))["summary"]["current_state"] == "Turns 1 to 1 were summarised."


async def test_a_section_from_a_summarised_turn_can_still_be_cited(api, control, knowledge):
    chat = await Chat.start(api)
    first, second = await two_turns(chat, control, "My customer ID is C1001. look up: mobile data is not working")
    cited = first["references"][0]
    await summary_job(control, second)

    turn = await say(chat, control, f"recall {cited['ref']}")
    # The search's result was not sent, only the summary. The reference is checked against the saved conversation.
    assert await sent_summary(turn) == summaries.decision_id(second["turn_id"])
    assert turn["status"] == "completed" and tool_calls(await chat.events(turn["turn_id"])) == []
    assert MANUAL_URL in turn["reply"] and f"[{cited['ref']}]" not in turn["reply"]
    assert turn["references"] == [cited] and cited["text"]

    refused = await chat.say("recall S999")  # a section no search ever returned is still refused
    assert refused["status"] == "failed" and refused["references"] == []


async def test_a_turn_run_again_after_a_crash_is_sent_the_summary_it_was_first_sent(api, control, workers):
    chat = await Chat.start(api)
    first, second = await two_turns(chat, control)
    await summary_job(control, second)
    third = await say(chat, control, "recount")

    posted = await chat.post("slow recount")
    fourth_id = posted.json()["turn_id"]
    await asyncio.sleep(0.8)  # the turn has begun and is waiting for the model
    workers.kill()
    # While no worker runs, a newer summary is finished.
    await summaries.save(
        conversation_id=chat.id, turn_id=third["turn_id"], through_turn_id=third["turn_id"],
        summary={"customer": {"identified": True, "customer_id": "C1001"}, "current_state": "Turns 1 to 3 were summarised."},
        version=1, characters_before=900, characters_after=90, tokens_at_trigger=1600, settings={},
    )  # fmt: skip
    workers.restart(**ENV)

    fourth = await chat.turn(fourth_id, timeout=60)
    await result(control, fourth_id)
    # The turn's start is not decided again: it is sent the summary it was first sent, not the newer one.
    assert fourth["reply"] == SUMMARISED.format(whole=1, markers=0, first=1, last=1, after=3)
    assert await sent_summary(fourth) == summaries.decision_id(second["turn_id"])

    fifth = await say(chat, control, "recount")  # the next turn is sent the newer one
    assert fifth["reply"] == SUMMARISED.format(whole=0, markers=0, first=1, last=3, after=2)
    assert await sent_summary(fifth) == summaries.decision_id(third["turn_id"])


async def test_the_first_turn_on_a_new_summary_makes_no_size_check_and_the_next_one_does(api, control, workers):
    # Elision's limit is set low too, just over the size after the first turn, and no recent result is kept whole.
    workers.restart(**ENV, ELISION_LIMITS=json.dumps({"default": {"trigger_tokens": 1250, "min_freed_tokens": 100}}), ELISION_KEEP_RECENT_RESULTS=0)
    try:
        chat = await Chat.start(api)
        first, second = await two_turns(chat, control)
        await summary_job(control, second)

        # A long message, so that this turn ends over elision's limit and under compaction's.
        third = await say(chat, control, "recount " + "and so on " * 50)
        # The last count is the second turn's, of the conversation before the summary, and it is over elision's
        # limit. It says nothing about what this turn is sent, so nothing is decided: the bills are sent whole.
        assert third["reply"] == SUMMARISED.format(whole=1, markers=0, first=1, last=1, after=2)
        assert [each["kind"] for each in await replacements.decisions(chat.id)] == ["compaction"]
        size = (await considered(control, third))["tokens"]
        assert 1250 <= size < 1500

        fourth = await say(chat, control, "recount")
        # Now the last count is the third turn's, which was sent the same summary. It is over the limit, so elision decides.
        assert fourth["reply"] == SUMMARISED.format(whole=0, markers=1, first=1, last=1, after=3)
        (elided,) = [each for each in await replacements.decisions(chat.id) if each["kind"] == "elision"]
        assert (elided["outcome"], elided["turn_id"], elided["tokens_at_trigger"]) == ("elided", fourth["turn_id"], size)
    finally:
        workers.restart(**ENV)
