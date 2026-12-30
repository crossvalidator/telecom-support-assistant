"""The job that writes a summary, run by a real worker on the scripted summarising model.

No turn asks for a summary here: each test puts the job on the queue itself.
"""

import asyncio

import pytest

from telco import jobs
from telco.context import replacements, summaries
from telco.runtime import COMPACTIONS_QUEUE
from tests.agent.helpers import Chat, saved_messages
from tests.payments.helpers import result

SETTINGS = {"trigger_tokens": 1000, "handoff_tokens": 9000, "keep_recent_turns": 1}


@pytest.fixture(scope="module", autouse=True)
def slow_summaries(stack):
    """A worker whose summarising model takes a while when the conversation says "summary-slow"."""
    stack["workers"].restart(FAKE_SLOW_SECONDS=2)
    yield
    stack["workers"].restart()


async def talk(api, *said: str) -> tuple[Chat, list[str]]:
    chat = await Chat.start(api)
    turns = [await chat.say(text) for text in said]
    assert [turn["status"] for turn in turns] == ["completed"] * len(said)
    return chat, [turn["turn_id"] for turn in turns]


def job(chat: Chat, turn_id: str, through: str, **changes) -> dict:
    values = {"previous_compaction_id": None, "tokens_at_trigger": 1200, "summary": "support_agent", "settings": SETTINGS}
    return jobs.compact_conversation(conversation_id=chat.id, turn_id=turn_id, through_turn_id=through, **{**values, **changes})


async def ask(control, job: dict, **options) -> str:
    """Put the job on its queue, as a turn's end will, and return its ID."""
    workflow_id = summaries.decision_id(job["turn_id"])
    await control.dbos.enqueue_async(
        {"workflow_name": "compact_conversation", "queue_name": COMPACTIONS_QUEUE, "workflow_id": workflow_id, **options}, job
    )
    return workflow_id


async def test_a_job_writes_a_summary_of_the_turns_it_was_given_and_changes_nothing_saved(api, control):
    chat, (first, second, third) = await talk(api, "My customer ID is C1001. What plan am I on?", "What bills do I have?", "thanks")
    before = [await saved_messages(turn) for turn in (first, second, third)]

    ended = await result(control, await ask(control, job(chat, third, second)))

    assert ended == {"outcome": "compacted", "decision_id": summaries.decision_id(third), "through_turn_id": second}
    newest = await summaries.newest(chat.id)
    assert (newest["decision_id"], newest["through_turn_id"], newest["version"]) == (summaries.decision_id(third), second, 1)
    # The scripted model says what it read: the first two turns, in which a tool result named the customer.
    assert newest["summary"]["current_state"] == "Turns 1 to 2 were summarised."
    assert newest["summary"]["customer"] == {"identified": True, "customer_id": "C1001", "name": None}
    assert newest["characters_before"] > newest["characters_after"] > 0

    (made,) = await replacements.decisions(chat.id)
    assert (made["kind"], made["outcome"], made["turn_id"], made["tokens_at_trigger"]) == ("compaction", "compacted", third, 1200)
    assert made["settings"] == {
        **SETTINGS, "through_turn_id": second, "previous_compaction_id": None, "summary": "support_agent", "model": "fake-agent", "schema_version": 1,
    }  # fmt: skip
    assert [await saved_messages(turn) for turn in (first, second, third)] == before


async def test_a_second_summary_starts_from_the_first_and_reads_the_turns_since(api, control):
    chat, (first, second, third, fourth) = await talk(api, "My customer ID is C1001.", "What bills do I have?", "What plan am I on?", "thanks")
    await result(control, await ask(control, job(chat, third, first)))
    earlier = await summaries.newest(chat.id)

    await result(control, await ask(control, job(chat, fourth, third, previous_compaction_id=earlier["decision_id"])))

    newest = await summaries.newest(chat.id)
    assert newest["through_turn_id"] == third and newest["summary"]["current_state"] == "Turns 2 to 3 were summarised."
    assert newest["summary"]["established_facts"] == [{"claim": "An earlier summary covered turns 1 to 1.", "turn": 1}]
    # Turn 1, where the customer was identified, was not read again: who they are reached this summary through the first.
    assert newest["summary"]["customer"] == {"identified": True, "customer_id": "C1001", "name": None}
    assert await summaries.get(earlier["decision_id"]) == earlier  # the first is as it was saved


async def test_an_answer_that_never_fits_the_fields_fails_the_job_and_is_on_record(api, control, workers):
    chat, (first, second) = await talk(api, "summary-fails", "thanks")

    ended = await result(control, await ask(control, job(chat, second, first)))

    assert ended["outcome"] == "failed" and ended["reason"].startswith("UnexpectedModelBehavior")
    (made,) = await replacements.decisions(chat.id)
    assert (made["kind"], made["outcome"], made["reason"]) == ("compaction", "failed", ended["reason"])
    assert made["settings"]["model"] == "fake-agent" and made["settings"]["through_turn_id"] == first
    assert await summaries.newest(chat.id) is None
    assert "compacting the conversation failed" in workers.current.output()
    # The conversation is unharmed: its next turn runs as any other.
    assert (await chat.say("What plan am I on?"))["status"] == "completed"


async def test_a_summarising_model_that_cannot_be_reached_is_tried_again_and_then_the_job_fails(api, control):
    chat, (first, second) = await talk(api, "summary-breaks", "thanks")

    ended = await result(control, await ask(control, job(chat, second, first)))

    assert ended["outcome"] == "failed"
    # Three attempts, as the test worker is set to make, and the reason says what the last one met.
    assert "write_summary has exceeded its maximum of 3 retries" in ended["reason"]
    assert ended["reason"].endswith("Last attempt: RuntimeError: the summarising model could not be reached")
    (made,) = await replacements.decisions(chat.id)
    assert (made["outcome"], made["reason"]) == ("failed", ended["reason"])
    attempts = await control.dbos.list_workflow_steps_async(summaries.decision_id(second))
    assert [step["function_name"] for step in attempts] == ["write_summary", "record_compaction_failure"]


async def test_a_job_for_fields_no_agent_registered_fails_with_that_reason(api, control):
    chat, (first, second) = await talk(api, "hello", "thanks")
    ended = await result(control, await ask(control, job(chat, second, first, summary="nobody")))
    assert ended["outcome"] == "failed" and ended["reason"] == "no summary is registered as 'nobody'"
    (made,) = await replacements.decisions(chat.id)
    assert made["settings"]["model"] is None and made["reason"] == ended["reason"]


async def test_the_same_job_queued_twice_writes_one_summary(api, control):
    chat, (first, second) = await talk(api, "hello", "thanks")
    one, two = await ask(control, job(chat, second, first)), await ask(control, job(chat, second, first))
    assert one == two
    await result(control, one)
    assert len(await replacements.decisions(chat.id)) == 1


async def test_a_second_job_for_a_conversation_is_refused_while_its_first_is_unfinished(api, control):
    """What a turn's end will rely on: queued with the conversation as its deduplication ID, a job has no twin."""
    from dbos._error import DBOSQueueDeduplicatedError

    chat, (first, second, third) = await talk(api, "summary-slow", "hello", "thanks")
    running = await ask(control, job(chat, second, first), deduplication_id=chat.id)
    with pytest.raises(DBOSQueueDeduplicatedError):
        await ask(control, job(chat, third, second), deduplication_id=chat.id)

    assert (await result(control, running))["outcome"] == "compacted"
    # Once the first has ended, the conversation may have another.
    assert (await result(control, await ask(control, job(chat, third, second), deduplication_id=chat.id)))["outcome"] == "compacted"
    assert [each["turn_id"] for each in await replacements.decisions(chat.id)] == [second, third]


async def test_a_job_whose_worker_dies_is_carried_on_by_the_next_worker(api, control, workers):
    chat, (first, second) = await talk(api, "summary-slow", "thanks")
    running = await ask(control, job(chat, second, first))
    await asyncio.sleep(0.8)  # the job is with the summarising model
    assert await replacements.decisions(chat.id) == []

    workers.kill()
    workers.restart(FAKE_SLOW_SECONDS=2)

    assert (await result(control, running, timeout=60))["outcome"] == "compacted"
    assert (await summaries.newest(chat.id))["through_turn_id"] == first
