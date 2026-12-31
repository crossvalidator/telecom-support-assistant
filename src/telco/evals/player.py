"""Plays a scenario against the API with nobody watching, and keeps everything the API said.

It does what the terminal client does, over the same endpoints: post a
message, follow the conversation's events to the end of the turn, answer a
payment request. Nothing is drawn. Every wait has a time limit, and a wait
that runs out ends the scenario as not completed.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any, Awaitable, Callable

import httpx

from .. import cli
from .checks import Played


class NotCompleted(Exception):
    """The scenario could not be played to its end: the system did not answer in time, or refused a request."""


class Player:
    def __init__(self, api: httpx.AsyncClient, step_seconds: float, after_turn: Callable[[str], Awaitable[None]] | None = None) -> None:
        """``after_turn`` is awaited with a turn's ID each time one ends, before the customer's next step."""
        self.api, self.step_seconds, self.after_turn = api, step_seconds, after_turn
        self.conversation_ids: list[str] = []
        self.request_ids: list[str] = []
        self.events: list[dict[str, Any]] = []
        self.cursor = "0"

    @property
    def conversation_id(self) -> str:
        return self.conversation_ids[-1]

    async def start(self) -> None:
        created = await self.api.post("/conversations")
        if created.status_code != 201:
            raise NotCompleted(f"could not start a conversation: {created.status_code} {created.text[:200]}")
        self.conversation_ids.append(created.json()["conversation_id"])
        self.cursor = "0"

    async def follow(self, done: Callable[[dict[str, Any]], Any], waiting_for: str) -> None:
        """Read the conversation's events, from where the last read stopped, until ``done`` says so."""

        async def read() -> None:
            url = f"/conversations/{self.conversation_id}/events"
            async with self.api.stream("GET", url, headers={"Last-Event-ID": self.cursor}, timeout=None) as response:
                response.raise_for_status()
                async for line in response.aiter_lines():
                    if not line.startswith("data: "):
                        continue
                    event = json.loads(line[6:])
                    self.cursor = event["id"]
                    self.events.append(event)
                    if event["type"] == "payment_request":
                        self.saw_request(event["data"]["request"]["request_id"])
                    if await _maybe(done(event)):
                        return

        try:
            async with asyncio.timeout(self.step_seconds):
                await read()
        except TimeoutError:
            raise NotCompleted(f"{waiting_for} did not come within {self.step_seconds:g} seconds") from None
        except httpx.HTTPError as error:
            raise NotCompleted(f"the event stream failed while waiting for {waiting_for}: {type(error).__name__}") from None

    def saw_request(self, request_id: str) -> None:
        if request_id not in self.request_ids:
            self.request_ids.append(request_id)

    # ------------------------------------------------------------ the driver that scenarios.play asks for

    async def say(self, text: str, interrupt: bool = False) -> None:
        posted = await self.api.post(f"/conversations/{self.conversation_id}/messages", json={"text": text}, headers={"Idempotency-Key": str(uuid.uuid4())})
        if posted.status_code not in (200, 202):
            raise NotCompleted(f"message not accepted: {posted.status_code} {posted.text[:200]}")
        turn_id = posted.json()["turn_id"]

        async def ended(event: dict[str, Any]) -> bool:
            nonlocal interrupt
            if interrupt and event["type"] == "model_text":
                interrupt = False
                await self.api.post(f"/turns/{turn_id}/cancel")
            return event["type"] == "turn_end" and event["workflow_id"] == turn_id

        await self.follow(ended, "the end of the turn")
        await self.turn_ended(turn_id)

    async def turn_ended(self, turn_id: str) -> None:
        if self.after_turn is None:
            return
        try:
            async with asyncio.timeout(self.step_seconds):
                await self.after_turn(turn_id)
        except TimeoutError:
            raise NotCompleted(f"what follows the end of a turn did not finish within {self.step_seconds:g} seconds") from None

    async def fault(self, setting: str) -> None:
        await cli.fault(setting.split(), quiet=True)

    async def leave(self, note: str) -> None:
        await self.start()

    async def open_request(self) -> dict[str, Any] | None:
        view = (await self.api.get(f"/conversations/{self.conversation_id}")).json()
        waiting = view.get("open_payment_request")
        if not waiting or waiting["status"] != "awaiting_approval":
            return None
        self.saw_request(waiting["request_id"])
        return (await self.api.get(f"/payment-requests/{waiting['request_id']}")).json()

    async def decide(self, request: dict[str, Any], decision: str) -> None:
        usable = [method for method in request["payment_methods"] if method["usable"]]
        method = usable[0]["payment_method_id"] if decision == "approve" and usable else None
        body = {"decision": decision, "amount_cents": request["amount_cents"], "payment_method_id": method, "conversation_id": self.conversation_id}
        reply = await self.api.post(f"/payment-requests/{request['request_id']}/decision", json=body)
        if reply.status_code != 200:
            raise NotCompleted(f"decision not accepted: {reply.status_code} {reply.text[:200]}")
        if decision == "decline":
            await self.follow(lambda e: e["type"] == "assistant_message", "the message after a decline")
        else:
            # The payment workflow reports the outcome, then gives the assistant a turn to explain it.
            await self.follow(lambda e: e["type"] == "turn_end" and e["data"].get("origin") == "system", "the assistant's turn after the payment")
            await self.turn_ended(self.events[-1]["workflow_id"])

    # ------------------------------------------------------------ what was recorded

    async def played(self) -> Played:
        """Everything the API holds about the conversations played so far."""
        conversations = [(await self.api.get(f"/conversations/{one}")).json() for one in self.conversation_ids]
        requests = [(await self.api.get(f"/payment-requests/{one}")).json() for one in self.request_ids]
        return Played(conversations=conversations, events=self.events, requests=requests)


async def _maybe(value: Any) -> Any:
    return await value if asyncio.iscoroutine(value) else value
