"""Control signals: a message to work that is running, telling it to change what it is doing.

There is one signal, "stop this turn". The API sends it; every worker
receives it, and the worker running that turn acts on it.

A signal is a fast path, not the record. It travels on a Redis pub/sub
channel, which keeps nothing: a worker that is not connected when a signal is
sent never sees it. So the sender first writes the request in Postgres, and
the receiver reads Postgres again whenever it joins the channel.
"""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import suppress
from typing import Any, AsyncIterator, Awaitable, Callable

from . import events
from .config import settings

log = logging.getLogger("telco.signals")

VERSION = 1
CHANNEL = "control"


def cancel_turn(*, turn_id: str, conversation_id: str) -> dict[str, Any]:
    """Stop a turn. The request itself is ``cancel_requested_at`` on the turn's row; this only says "look now"."""
    return {"v": VERSION, "type": "cancel_turn", "turn_id": turn_id, "conversation_id": conversation_id}


async def send(signal: dict[str, Any]) -> None:
    """Send a signal to every worker listening. Best effort: the request is already in Postgres."""
    try:
        await events.client().publish(CHANNEL, json.dumps(signal))
    except Exception:
        log.warning("signal not sent", extra={"signal_type": signal["type"]}, exc_info=True)


async def receive(joined: Callable[[], Awaitable[None]]) -> AsyncIterator[dict[str, Any]]:
    """Every signal sent while this process is on the channel. Never ends.

    ``joined`` is awaited each time the channel is joined, the first time and
    after every lost connection. It is where the receiver reads Postgres for
    whatever was sent while it was away.
    """
    while True:
        channel = events.client().pubsub()
        try:
            await channel.subscribe(CHANNEL)
            await joined()
            while True:
                # Waits for a signal. The timeout only keeps the wait shorter than the client's own read timeout.
                message = await channel.get_message(ignore_subscribe_messages=True, timeout=settings.events_wait_seconds)
                if message is None:
                    continue
                signal = _read(message["data"])
                if signal is not None:
                    yield signal
        except Exception:
            log.warning("signal channel lost; joining again", exc_info=True)
            await asyncio.sleep(settings.signals_rejoin_seconds)
        finally:
            with suppress(Exception):
                await channel.aclose()


def _read(data: str) -> dict[str, Any] | None:
    """A signal this version understands, or ``None`` for anything else on the channel."""
    try:
        signal = json.loads(data)
    except ValueError:
        signal = None
    if not isinstance(signal, dict) or signal.get("v") != VERSION or "type" not in signal:
        log.warning("signal ignored", extra={"signal": str(data)[:200]})
        return None
    return signal
