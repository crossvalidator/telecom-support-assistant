"""Turns that are slow, cancelled, or cut off by a worker that dies."""

import asyncio

import pytest

from tests.agent.helpers import Chat, payment_requests, tool_calls, types
from tests.payments.helpers import bill_status, step_names, workflow_row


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


async def test_cancel_stops_a_running_turn_before_its_next_model_call(api):
    chat = await Chat.start(api)
    posted = (await chat.post("slow: what plans are on offer?")).json()
    await asyncio.sleep(0.5)
    accepted = await api.post(f"/turns/{posted['turn_id']}/cancel")
    assert accepted.status_code == 202
    await api.post(f"/turns/{posted['turn_id']}/cancel")  # asked twice: still one cancel

    turn = await chat.turn(posted["turn_id"])
    assert (turn["status"], turn["reason"], turn["reply"]) == ("cancelled", "cancel_requested", None)
    found = await chat.events(posted["turn_id"])
    # The tool the model had already asked for ran; the reply was never written.
    assert tool_calls(found) == ["get_plans"] and "model_text" not in types(found)
    assert found[-1]["type"] == "turn_end" and found[-1]["data"]["status"] == "cancelled"
    assert (await chat.say("hello"))["status"] == "completed"


async def test_worker_dies_mid_turn_after_starting_a_payment_request(api, workers):
    chat = await Chat.start(api)
    posted = (await chat.post("I'm C1002, stall, and I want to pay my overdue bill")).json()
    turn_id = posted["turn_id"]

    # Wait until the payment request exists, then kill the worker while the model is writing its reply.
    for _ in range(200):
        if payment_requests("C1002"):
            break
        await asyncio.sleep(0.05)
    await asyncio.sleep(0.3)
    workers.kill()

    # What Postgres knows: the turn is running, its workflow unfinished, the request made, the bill waiting.
    assert (await api.get(f"/turns/{turn_id}")).json()["status"] == "running"
    assert workflow_row(turn_id)["status"] == "PENDING"
    assert bill_status() == "Awaiting Payment"
    steps_before = step_names(turn_id)
    assert "identify_customer" in steps_before and "get_bills" in steps_before

    # A new worker with the same executor ID finds the turn and finishes it.
    workers.restart(FAKE_SLOW_SECONDS=2)
    turn = await chat.turn(turn_id)
    assert turn["status"] == "completed" and "payment request for bill B1005" in turn["reply"]

    # Nothing was done twice: one request, one request event, each tool called once.
    assert len(payment_requests("C1002")) == 1
    found = await chat.events()
    assert types(found).count("payment_request") == 1 and types(found).count("turn_start") == 1
    assert tool_calls(found) == ["identify_customer", "get_bills", "start_bill_payment"]
    assert step_names(turn_id)[: len(steps_before)] == steps_before
    assert workflow_row(turn_id) == {"status": "SUCCESS", "recovery_attempts": 2}


async def test_a_message_sent_while_the_worker_is_down_is_answered_when_it_returns(api, workers):
    chat = await Chat.start(api)
    workers.kill()
    posted = await chat.post("hello")
    assert posted.status_code == 202  # the API only writes rows
    await asyncio.sleep(0.5)
    assert (await api.get(f"/turns/{posted.json()['turn_id']}")).json()["status"] == "queued"

    workers.restart(FAKE_SLOW_SECONDS=2)
    assert (await chat.turn(posted.json()["turn_id"]))["status"] == "completed"
