"""The conversation endpoints: starting a turn safely, and following its events."""

import json
import uuid

from telco import db
from tests.agent.helpers import Chat


async def test_the_same_message_posted_twice_is_one_turn(api):
    chat = await Chat.start(api)
    key = str(uuid.uuid4())
    first = await chat.post("hello", key)
    second = await chat.post("hello", key)
    assert (first.status_code, second.status_code) == (202, 200)
    assert first.json()["turn_id"] == second.json()["turn_id"]
    await chat.turn(first.json()["turn_id"])
    third = await chat.post("hello", key)  # also after the turn has ended
    assert third.json()["turn_id"] == first.json()["turn_id"] and third.json()["status"] == "completed"

    assert db.query_one("SELECT count(*) AS n FROM support.turns WHERE conversation_id = %s", (chat.id,))["n"] == 1
    assert [e["type"] for e in await chat.events()].count("turn_start") == 1
    # The same key with different words is a client's mistake, and is said so.
    different = await chat.post("something else", key)
    assert (different.status_code, different.json()["error"]) == (422, "idempotency_key_reused")


async def test_bad_requests_are_refused_clearly(api):
    chat = await Chat.start(api)
    no_key = await api.post(f"/conversations/{chat.id}/messages", json={"text": "hello"})
    assert no_key.status_code == 422
    empty = await api.post(f"/conversations/{chat.id}/messages", json={"text": ""}, headers={"Idempotency-Key": str(uuid.uuid4())})
    assert empty.status_code == 422
    unknown = str(uuid.uuid4())
    nowhere = await api.post(f"/conversations/{unknown}/messages", json={"text": "hi"}, headers={"Idempotency-Key": str(uuid.uuid4())})
    assert (nowhere.status_code, nowhere.json()) == (404, {"error": "not_found"})
    assert (await api.get(f"/conversations/{unknown}")).status_code == 404
    assert (await api.get(f"/conversations/{unknown}/events")).status_code == 404
    assert (await api.get(f"/conversations/{chat.id}/events", headers={"Last-Event-ID": "abc"})).status_code == 400
    assert (await api.get(f"/turns/{unknown}")).status_code == 404
    assert (await api.post(f"/turns/{unknown}/cancel")).status_code == 404


async def test_a_finished_turn_cannot_be_cancelled(api):
    chat = await Chat.start(api)
    turn = await chat.say("hello")
    refused = await api.post(f"/turns/{turn['turn_id']}/cancel")
    assert (refused.status_code, refused.json()["error"]) == (409, "already_ended")


async def read_stream(api, conversation_id: str, *, last_event_id: str | None = None, stop_after: int | None = None) -> list[dict]:
    """Read server-sent events until a ``turn_end`` (or ``stop_after`` events), then hang up."""
    headers = {"Last-Event-ID": last_event_id} if last_event_id else {}
    seen: list[dict] = []
    async with api.stream("GET", f"/conversations/{conversation_id}/events", headers=headers) as response:
        assert response.status_code == 200 and response.headers["content-type"].startswith("text/event-stream")
        event: dict = {}
        async for line in response.aiter_lines():
            if line.startswith("id: "):
                event["id"] = line[4:]
            elif line.startswith("event: "):
                event["type"] = line[7:]
            elif line.startswith("data: "):
                event["data"] = json.loads(line[6:])
            elif line == "" and event:
                seen.append(event)
                if event["type"] == "turn_end" or (stop_after and len(seen) >= stop_after):
                    return seen
                event = {}
    return seen


async def test_a_dropped_event_stream_resumes_with_no_gap_and_no_repeat(api):
    chat = await Chat.start(api)
    posted = await chat.post("Show my bills. Customer ID C1001")
    await chat.turn(posted.json()["turn_id"])
    everything = [e["id"] for e in await chat.events()]
    assert len(everything) >= 6

    # The connection drops after three events...
    first = await read_stream(api, chat.id, stop_after=3)
    assert [e["id"] for e in first] == everything[:3]
    # ...and the client reconnects saying which event it saw last.
    rest = await read_stream(api, chat.id, last_event_id=first[-1]["id"])
    assert [e["id"] for e in rest] == everything[3:]
    assert rest[-1]["type"] == "turn_end" and rest[-1]["data"]["data"]["status"] == "completed"
    # Each event says what it is and where it belongs.
    assert all(e["data"]["v"] == "1" and e["data"]["conversation_id"] == chat.id for e in first + rest)


async def test_events_arrive_while_the_turn_is_still_running(api):
    chat = await Chat.start(api)
    # Listening first, then posting: the stream delivers the turn as it happens.
    import asyncio

    listening = asyncio.create_task(read_stream(api, chat.id))
    await asyncio.sleep(0.2)
    posted = await chat.post("hello")
    seen = await asyncio.wait_for(listening, 20)
    assert [e["type"] for e in seen][0] == "turn_start" and seen[-1]["type"] == "turn_end"
    assert seen[-1]["data"]["workflow_id"] == posted.json()["turn_id"]
