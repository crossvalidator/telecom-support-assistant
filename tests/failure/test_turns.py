"""Turns that are slow, cancelled, or cut off by a worker that dies."""

import asyncio
import time

import pytest

from telco import conversations, events
from tests.agent.helpers import Chat, payment_requests, saved_messages, tool_calls, types
from tests.payments.helpers import bill_status, step_names, workflow_ended, workflow_row


@pytest.fixture(scope="module", autouse=True)
def slow_model(stack):
    """A worker whose scripted model takes two seconds over a message that says "slow" or "stall"."""
    stack["workers"].restart(FAKE_SLOW_SECONDS=2)
    yield
    stack["workers"].restart()


async def test_a_conversation_runs_one_turn_at_a_time(api):
    chat = await Chat.start(api)
    first = (await chat.post("slow hello")).json()
    second = (await chat.post("hello again")).json()
    await chat.turn(second["turn_id"])

    found = [(e["type"], e["workflow_id"]) for e in await chat.events() if e["type"] in ("turn_start", "turn_end")]
    assert found == [
        ("turn_start", first["turn_id"]), ("turn_end", first["turn_id"]),
        ("turn_start", second["turn_id"]), ("turn_end", second["turn_id"]),
    ]  # fmt: skip

    # Another conversation is not held up by this one.
    busy, other = await Chat.start(api), await Chat.start(api)
    slow = (await busy.post("slow hello")).json()
    quick = await other.say("hello")
    assert quick["status"] == "completed"
    assert (await api.get(f"/turns/{slow['turn_id']}")).json()["status"] in ("queued", "running")
    await busy.turn(slow["turn_id"])


async def model_text(chat: Chat, turn_id: str) -> str:
    return "".join(e["data"]["text"] for e in await chat.events(turn_id) if e["type"] == "model_text")


async def test_interrupt_in_the_middle_of_a_reply_keeps_what_was_written(api):
    chat = await Chat.start(api)
    posted = (await chat.post("drip hello")).json()
    turn_id = posted["turn_id"]
    for _ in range(100):  # wait until some of the reply has been streamed
        if await model_text(chat, turn_id):
            break
        await asyncio.sleep(0.05)
    assert (await api.post(f"/turns/{turn_id}/cancel")).status_code == 202
    await api.post(f"/turns/{turn_id}/cancel")  # asked twice: still one interrupt

    turn = await chat.turn(turn_id)
    assert (turn["status"], turn["reason"]) == ("cancelled", "cancel_requested")
    # The reply stopped part-way: the turn keeps exactly what the customer was shown.
    whole = "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
    assert turn["reply"] and whole.startswith(turn["reply"]) and turn["reply"] != whole
    assert await model_text(chat, turn_id) == turn["reply"]
    assert turn["usage"]["model_calls"] == 1
    found = await chat.events(turn_id)
    assert found[-1]["type"] == "turn_end" and found[-1]["data"]["status"] == "cancelled"

    # The model's history holds the message, the half reply, and a note that it was interrupted.
    kept = await saved_messages(turn_id)
    assert "drip hello" in kept and turn["reply"] in kept and "[Automated message] The user interrupted the previous turn" in kept
    # The conversation carries on, and the workflow ended normally: nothing is left running.
    assert (await chat.say("hello"))["status"] == "completed"
    assert (await workflow_ended(turn_id))["status"] == "SUCCESS"


async def test_interrupt_before_a_tool_runs_stops_the_tool(api):
    chat = await Chat.start(api)
    posted = (await chat.post("slow: what plans are on offer?")).json()
    await asyncio.sleep(0.5)  # the model is still thinking
    assert (await api.post(f"/turns/{posted['turn_id']}/cancel")).status_code == 202

    turn = await chat.turn(posted["turn_id"])
    assert (turn["status"], turn["reply"]) == ("cancelled", None)
    found = await chat.events(posted["turn_id"])
    # The model was about to ask for a tool when it was interrupted. No tool was run.
    assert "tool_result" not in types(found) and "get_plans" not in await step_names(posted["turn_id"])
    assert "what plans are on offer" in await saved_messages(posted["turn_id"])
    # Asked again, it is answered: the unfinished tool call in the history does not get in the way.
    again = await chat.say("what plans are on offer?")
    assert again["status"] == "completed" and "Basic Plan" in again["reply"]


async def test_interrupt_while_the_model_says_nothing_stops_at_once(api):
    chat = await Chat.start(api)
    posted = (await chat.post("silent hello")).json()  # the scripted model sends nothing for twenty seconds
    await asyncio.sleep(0.5)
    asked = time.monotonic()
    assert (await api.post(f"/turns/{posted['turn_id']}/cancel")).status_code == 202

    turn = await chat.turn(posted["turn_id"])
    # The turn did not wait for the model: it was told to stop, and stopped.
    assert time.monotonic() - asked < 5
    assert (turn["status"], turn["reason"], turn["reply"]) == ("cancelled", "cancel_requested", None)
    # The workflow ended normally, and the conversation carries on.
    assert (await workflow_ended(posted["turn_id"]))["status"] == "SUCCESS"
    assert "silent hello" in await saved_messages(posted["turn_id"])
    # A turn that ended with no answer at all does not disturb the ones after it: each keeps its own
    # message and its own reply.
    for text in ("hello", "what plans are on offer?"):
        after = await chat.say(text)
        assert after["status"] == "completed" and after["reply"]
        assert text in await saved_messages(after["turn_id"])
    assert "Basic Plan" in after["reply"]


async def test_a_stop_request_whose_signal_was_lost_still_stops_the_turn(api):
    chat = await Chat.start(api)
    posted = (await chat.post("slow: what plans are on offer?")).json()
    await asyncio.sleep(0.5)
    # The request is written on the turn's row, as the API writes it, but no signal is sent.
    await conversations.request_cancel(posted["turn_id"])

    turn = await chat.turn(posted["turn_id"])
    # The turn reads the row when the model's answer is complete: it stops there, and the tool it asked for is not run.
    assert (turn["status"], turn["reply"]) == ("cancelled", None)
    assert "tool_result" not in types(await chat.events(posted["turn_id"])) and "get_plans" not in await step_names(posted["turn_id"])


async def test_a_worker_that_lost_the_signal_channel_catches_up_when_it_joins_again(api):
    chat = await Chat.start(api)
    posted = (await chat.post("silent hello")).json()
    await asyncio.sleep(0.5)
    await conversations.request_cancel(posted["turn_id"])  # written, and no signal sent
    asked = time.monotonic()
    # Every worker's connection to the signal channel is dropped. On joining again each reads the rows of its turns.
    await events.client().client_kill_filter(_type="pubsub")

    turn = await chat.turn(posted["turn_id"])
    assert time.monotonic() - asked < 8
    assert (turn["status"], turn["reason"]) == ("cancelled", "cancel_requested")


async def test_interrupt_of_a_turn_still_waiting_in_the_queue(api):
    chat = await Chat.start(api)
    first = (await chat.post("slow hello")).json()
    second = (await chat.post("what plans are on offer?")).json()  # waits behind the first
    assert (await api.post(f"/turns/{second['turn_id']}/cancel")).status_code == 202

    assert (await chat.turn(first["turn_id"]))["status"] == "completed"
    turn = await chat.turn(second["turn_id"])
    assert (turn["status"], turn["usage"]["model_calls"]) == ("cancelled", 0)
    # Its message is still part of the conversation the model sees.
    assert "what plans are on offer?" in await saved_messages(second["turn_id"])


async def test_ctrl_c_in_the_terminal_client_interrupts_the_turn(api, stack):
    """The real client, as a process: type a message, press Ctrl+C while the reply streams, type again."""
    import codecs
    import os
    import signal
    import sys

    client = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "telco.cli", "chat",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        env={**os.environ, "API_URL": stack["api_url"], "COLUMNS": "200"},
    )  # fmt: skip
    seen = ""
    decode = codecs.getincrementaldecoder("utf-8")().decode  # a read may end part-way through a character

    async def until(text: str, timeout: float = 20) -> None:
        nonlocal seen
        async with asyncio.timeout(timeout):
            while text not in seen:
                seen += decode(await client.stdout.read(200))

    try:
        await until("Conversation ")
        client.stdin.write(b"drip hello\n")
        await client.stdin.drain()
        await until("two ")
        client.send_signal(signal.SIGINT)
        await until("(interrupted; what was written so far is kept)")
        assert "sixteen" not in seen
        client.stdin.write(b"hello\n/quit\n")
        await client.stdin.drain()
        await until("To come back: make chat c=")
        assert "What would you like to do?" in seen
    finally:
        if client.returncode is None:
            client.kill()
        await client.wait()
    conversation_id = seen.split("Conversation ")[1].split()[0]
    view = (await api.get(f"/conversations/{conversation_id}")).json()
    assert [t["status"] for t in view["turns"]] == ["cancelled", "completed"]


async def test_worker_dies_mid_turn_after_starting_a_payment_request(api, workers):
    chat = await Chat.start(api)
    posted = (await chat.post("I'm C1002, stall, and I want to pay my overdue bill")).json()
    turn_id = posted["turn_id"]

    # Wait until the payment request exists, then kill the worker while the model is writing its reply.
    for _ in range(200):
        if await payment_requests("C1002"):
            break
        await asyncio.sleep(0.05)
    await asyncio.sleep(0.3)
    workers.kill()

    # What Postgres knows: the turn is running, its workflow unfinished, the request made, the bill waiting.
    assert (await api.get(f"/turns/{turn_id}")).json()["status"] == "running"
    assert (await workflow_row(turn_id))["status"] == "PENDING"
    assert await bill_status() == "Awaiting Payment"
    steps_before = await step_names(turn_id)
    assert "identify_customer" in steps_before and "get_bills" in steps_before

    # A new worker with the same executor ID finds the turn and finishes it.
    workers.restart(FAKE_SLOW_SECONDS=2)
    turn = await chat.turn(turn_id)
    assert turn["status"] == "completed" and "payment request for bill B1005" in turn["reply"]

    # Nothing was done twice: one request, one request event, each tool called once.
    assert len(await payment_requests("C1002")) == 1
    found = await chat.events()
    assert types(found).count("payment_request") == 1 and types(found).count("turn_start") == 1
    assert tool_calls(found) == ["identify_customer", "get_bills", "send_payment_request"]
    assert (await step_names(turn_id))[: len(steps_before)] == steps_before
    assert await workflow_ended(turn_id) == {"status": "SUCCESS", "recovery_attempts": 2}


async def test_a_message_sent_while_the_worker_is_down_is_answered_when_it_returns(api, workers):
    chat = await Chat.start(api)
    workers.kill()
    posted = await chat.post("hello")
    assert posted.status_code == 202  # the API only writes rows
    await asyncio.sleep(0.5)
    assert (await api.get(f"/turns/{posted.json()['turn_id']}")).json()["status"] == "queued"

    workers.restart(FAKE_SLOW_SECONDS=2)
    assert (await chat.turn(posted.json()["turn_id"]))["status"] == "completed"
