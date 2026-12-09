"""Live events for one conversation, on a Redis Stream.

Rule: only steps publish. Workflow code is re-run from the top after a crash,
so anything it did directly would be published again; a step that already
finished is skipped on the re-run.

A step that was cut off part-way *is* run again, so each event also carries a
dedupe key (conversation, workflow, step number, attempt, type). Redis keeps
the key for a day and drops a second event with the same key.

Events are a view for people watching. Postgres is the truth.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import weakref
from typing import Any

import redis.asyncio as redis
from dbos import DBOS

from .config import settings

log = logging.getLogger("telco.events")

VERSION = 1
DEDUPE_TTL_SECONDS = 24 * 3600

# Atomically: remember the dedupe key; append to the stream only if it was new.
_PUBLISH = """
if redis.call('SET', KEYS[2], '1', 'NX', 'EX', ARGV[1]) then
  return redis.call('XADD', KEYS[1], '*', unpack(ARGV, 2))
end
return false
"""

_clients: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, redis.Redis] = weakref.WeakKeyDictionary()


def stream_key(conversation_id: str) -> str:
    return f"conversation:{conversation_id}:events"


def client() -> redis.Redis:
    """One Redis client per event loop (a client cannot be shared across loops)."""
    loop = asyncio.get_running_loop()
    if loop not in _clients:
        if settings.redis_read_timeout_seconds <= settings.events_wait_seconds:
            raise ValueError("REDIS_READ_TIMEOUT_SECONDS must be longer than EVENTS_WAIT_SECONDS")
        _clients[loop] = redis.from_url(
            settings.redis_url, decode_responses=True, socket_timeout=settings.redis_read_timeout_seconds
        )
    return _clients[loop]


async def publish(
    conversation_id: str,
    type: str,
    data: dict[str, Any] | None = None,
    *,
    workflow_id: str,
    step_id: int,
    attempt: int,
    n: int = 0,
) -> str | None:
    """Append one event to the conversation's stream. Returns its stream ID, or ``None`` if it was a duplicate.

    The stream ID is the event's sequence number: Redis gives them out in
    order, and a reader resumes from the last one it saw. ``n`` tells apart
    several events of one type from the same step attempt (pieces of streamed text).
    """
    fields = [
        "v", str(VERSION),
        "type", type,
        "conversation_id", conversation_id,
        "workflow_id", workflow_id,
        "step_id", str(step_id),
        "attempt", str(attempt),
        "ts", f"{time.time():.3f}",
        "data", json.dumps(data or {}, default=str),
    ]  # fmt: skip
    dedupe = f"conversation:{conversation_id}:seen:{workflow_id}:{step_id}:{attempt}:{type}:{n}"
    return await client().eval(_PUBLISH, 2, stream_key(conversation_id), dedupe, DEDUPE_TTL_SECONDS, *fields)


def current_attempt() -> int:
    """Attempt number of the step we are inside, counted from 1."""
    status = DBOS.step_status
    return ((status.current_attempt if status else 0) or 0) + 1


async def from_step(conversation_id: str | None, type: str, data: dict[str, Any] | None = None, *, n: int = 0) -> None:
    """Publish from inside a step. Best effort.

    A payment must never fail because the event bus is down, so errors here
    are logged and swallowed. A piece of work that belongs to no conversation
    publishes nothing.
    """
    if conversation_id is None:
        return
    try:
        await publish(
            conversation_id, type, data, workflow_id=DBOS.workflow_id or "", step_id=DBOS.step_id or 0,
            attempt=current_attempt(), n=n,
        )  # fmt: skip
    except Exception:
        log.warning("event not published", extra={"event_type": type}, exc_info=True)


async def read(conversation_id: str, after: str = "0", block_ms: int | None = None) -> list[dict[str, Any]]:
    """Every event after stream ID ``after``, oldest first.

    With ``block_ms``, wait up to that long for the first new event instead of
    returning an empty list at once.
    """
    key = stream_key(conversation_id)
    if block_ms is None:
        rows = await client().xrange(key, min=f"({after}" if after != "0" else "-")
    else:
        found = await client().xread({key: after}, block=block_ms, count=100)
        rows = found[0][1] if found else []
    return [{"id": event_id, **fields, "data": json.loads(fields["data"])} for event_id, fields in rows]


async def last_id(conversation_id: str) -> str:
    """The ID of the conversation's newest event, or ``"0"`` if it has none. A reader starting from it sees only what comes next."""
    rows = await client().xrevrange(stream_key(conversation_id), count=1)
    return rows[0][0] if rows else "0"
