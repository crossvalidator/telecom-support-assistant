"""A customer talking to the assistant over HTTP, for tests."""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

import httpx

from telco import db, events

ENDED = ("completed", "stopped", "cancelled", "failed")
MANUAL_URL = "tech_support_manual.md#"


class Chat:
    """One conversation, driven the way the CLI drives it: post a message, then watch the turn."""

    def __init__(self, api: httpx.AsyncClient, conversation_id: str) -> None:
        self.api, self.id = api, conversation_id

    @classmethod
    async def start(cls, api: httpx.AsyncClient) -> "Chat":
        reply = await api.post("/conversations")
        assert reply.status_code == 201, reply.text
        return cls(api, reply.json()["conversation_id"])

    async def post(self, text: str, key: str | None = None) -> httpx.Response:
        return await self.api.post(
            f"/conversations/{self.id}/messages", json={"text": text}, headers={"Idempotency-Key": key or str(uuid.uuid4())}
        )

    async def turn(self, turn_id: str, timeout: float = 30) -> dict[str, Any]:
        """Wait for a turn to end and return it."""
        for _ in range(int(timeout / 0.05)):
            turn = (await self.api.get(f"/turns/{turn_id}")).json()
            if turn["status"] in ENDED:
                return turn
            await asyncio.sleep(0.05)
        raise TimeoutError(f"turn {turn_id} never ended: {turn}")

    async def say(self, text: str, timeout: float = 30) -> dict[str, Any]:
        """Send a message and return the finished turn."""
        posted = await self.post(text)
        assert posted.status_code == 202, posted.text
        return await self.turn(posted.json()["turn_id"], timeout)

    async def view(self) -> dict[str, Any]:
        return (await self.api.get(f"/conversations/{self.id}")).json()

    async def events(self, turn_id: str | None = None) -> list[dict[str, Any]]:
        """The conversation's events, oldest first; with ``turn_id``, only that turn's."""
        found = await events.read(self.id)
        return [e for e in found if turn_id is None or e["workflow_id"] == turn_id]

    async def system_turn(self, timeout: float = 30, written_by_code: bool = False) -> dict[str, Any]:
        """Wait for a turn the system started: the agent's turn once a payment has ended, or a message code wrote itself."""
        for _ in range(int(timeout / 0.05)):
            done = [
                t for t in (await self.view())["turns"]
                if t["origin"] == "system" and t["status"] in ENDED and (t["model"] is None) == written_by_code
            ]  # fmt: skip
            if done:
                return done[-1]
            await asyncio.sleep(0.05)
        raise TimeoutError("no system turn ended")

    async def decide(self, request: dict[str, Any], decision: str = "approve", method: str | None = "C1002-PM1") -> httpx.Response:
        body = {"decision": decision, "amount_cents": request["amount_cents"], "conversation_id": self.id}
        if decision == "approve":
            body["payment_method_id"] = method
        return await self.api.post(f"/payment-requests/{request['request_id']}/decision", json=body)


def types(found: list[dict[str, Any]]) -> list[str]:
    return [event["type"] for event in found]


def tool_calls(found: list[dict[str, Any]]) -> list[str]:
    return [event["data"]["tool"] for event in found if event["type"] == "tool_call"]


def shown_text(found: list[dict[str, Any]]) -> str:
    """The turn's reply as a client shows it, to compare with the reply that was saved.

    Streamed text is shown in pieces: a tool call ends one, and a blank line
    separates them. A ``step_reset`` throws away the piece being written, not
    the ones before it. The fixed transfer message arrives with the handoff.
    """
    pieces: list[str] = []
    piece = ""
    for event in found:
        if event["type"] == "model_text":
            piece += event["data"]["text"]
        elif event["type"] == "step_reset":
            piece = ""
        elif event["type"] in ("tool_call", "handoff"):
            if piece:
                pieces.append(piece)
            piece = ""
            if event["type"] == "handoff":
                pieces.append(event["data"]["message"])
    if piece:
        pieces.append(piece)
    return "\n\n".join(pieces)


async def payment_requests(customer_id: str) -> list[dict[str, Any]]:
    return await db.query("SELECT * FROM support.payment_requests WHERE customer_id = %s ORDER BY created_at", (customer_id,))


async def saved_messages(turn_id: str) -> str:
    row = await db.query_one("SELECT messages FROM support.messages WHERE turn_id = %s", (turn_id,))
    return json.dumps(row["messages"]) if row else ""
