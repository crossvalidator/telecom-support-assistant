"""A model that stops answering: the attempt is abandoned and retried, and the turn ends when its time is up."""

import time

import pytest

from tests.agent.helpers import Chat, saved_messages
from tests.payments.helpers import workflow_ended


@pytest.fixture(scope="module", autouse=True)
def short_limits(stack):
    """A worker that gives one attempt at a model call two seconds and a whole turn three.

    Its scripted model says nothing for twenty seconds over a message that says "silent" or "hiccup".
    """
    stack["workers"].restart(FAKE_SLOW_SECONDS=2, MODEL_TIMEOUT_SECONDS=2, TURN_MAX_SECONDS=3)
    yield
    stack["workers"].restart()


async def test_a_model_that_never_answers_ends_the_turn_when_its_time_is_up(api):
    chat = await Chat.start(api)
    sent = time.monotonic()
    posted = (await chat.post("silent hello")).json()
    waiting = (await chat.post("hello")).json()  # the conversation's next message, behind the stalled turn

    turn = await chat.turn(posted["turn_id"])
    # Nobody interrupted it. The first attempt was abandoned after two seconds, and the second when the turn's
    # three seconds were up: far short of the twenty the model would have taken.
    assert 2.5 < time.monotonic() - sent < 8
    assert (turn["status"], turn["reason"], turn["reply"]) == ("stopped", "time_limit", None)
    found = await chat.events(posted["turn_id"])
    assert found[-1]["type"] == "turn_end" and found[-1]["data"]["status"] == "stopped"
    # The workflow ended normally, and the model is told next time why there was no reply.
    assert (await workflow_ended(posted["turn_id"]))["status"] == "SUCCESS"
    kept = await saved_messages(posted["turn_id"])
    assert "silent hello" in kept and "[Automated message] The previous turn was stopped before a reply" in kept

    # The message that was waiting is answered, and so is one sent afterwards.
    assert (await chat.turn(waiting["turn_id"]))["status"] == "completed"
    after = await chat.say("what plans are on offer?")
    assert after["status"] == "completed" and "Basic Plan" in after["reply"]


async def test_an_attempt_that_stalls_is_abandoned_and_the_next_one_answers(api):
    chat = await Chat.start(api)
    sent = time.monotonic()
    turn = await chat.say("hiccup hello")  # the first attempt says nothing; the second answers at once
    assert 2 < time.monotonic() - sent < 3.5
    assert turn["status"] == "completed" and turn["reply"]
    assert turn["usage"]["model_calls"] == 1


async def test_time_running_out_in_the_middle_of_a_reply_keeps_what_was_written(api, workers):
    # Here the turn's time is shorter than an attempt's, and the reply arrives a word at a time over six seconds.
    workers.restart(FAKE_SLOW_SECONDS=6, MODEL_TIMEOUT_SECONDS=30, TURN_MAX_SECONDS=2)
    chat = await Chat.start(api)
    turn = await chat.say("drip hello")

    assert (turn["status"], turn["reason"]) == ("stopped", "time_limit")
    whole = "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
    assert turn["reply"] and whole.startswith(turn["reply"]) and turn["reply"] != whole
    shown = "".join(e["data"]["text"] for e in await chat.events(turn["turn_id"]) if e["type"] == "model_text")
    assert shown == turn["reply"]
    kept = await saved_messages(turn["turn_id"])
    assert turn["reply"] in kept and "[Automated message] The previous turn was stopped before a reply" in kept
    assert (await chat.say("hello"))["status"] == "completed"
