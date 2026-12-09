"""The HTTP API. It writes rows and reads rows; the worker does the work.

This process never runs a workflow and never calls a model.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from contextlib import asynccontextmanager
from typing import Annotated, AsyncIterator

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from .. import db, events
from ..config import settings
from ..control import Control, Refused
from ..observability import logs, tracing
from .schemas import Decision, Message, Resolution

STREAM_ID = re.compile(r"^\d+-\d+$")

log = logging.getLogger("telco.api")


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.apply_schema()
    app.state.control = Control(settings)
    log.info("api ready")
    yield
    app.state.control.close()
    db.close()


logs.configure("api")
tracing.configure("api")
app = FastAPI(title="Telecom support assistant", lifespan=lifespan)
tracing.instrument_app(app)


def control(request: Request) -> Control:
    return request.app.state.control


@app.exception_handler(Refused)
async def refused(request: Request, error: Refused) -> JSONResponse:
    return JSONResponse({"error": error.error, **error.detail}, status_code=error.http_status)


@app.exception_handler(HTTPException)
async def flat_errors(request: Request, error: HTTPException) -> JSONResponse:
    body = error.detail if isinstance(error.detail, dict) else {"error": str(error.detail)}
    return JSONResponse(body, status_code=error.status_code)


@app.get("/health")
async def health() -> dict:
    return {"ok": True}


# ---------------------------------------------------------------- conversations


@app.post("/conversations", status_code=201)
async def create_conversation(request: Request) -> dict:
    """Start a conversation. It has no customer until the agent has identified one."""
    return await control(request).create_conversation()


@app.get("/conversations/{conversation_id}")
async def get_conversation(request: Request, conversation_id: str) -> dict:
    """The conversation, every turn with its status and reply, and the payment request waiting on the customer."""
    found = await asyncio.to_thread(control(request).conversation, conversation_id)
    if found is None:
        raise HTTPException(404, detail={"error": "not_found"})
    # Where the event stream stands now: a client that has shown these turns listens from here.
    found["last_event_id"] = await events.last_id(conversation_id)
    return found


@app.post("/conversations/{conversation_id}/messages", status_code=202)
async def post_message(
    request: Request, conversation_id: str, body: Message, idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=8)]
) -> JSONResponse:
    """Send a message. Answers at once with the turn; the reply arrives on the event stream.

    ``Idempotency-Key`` is required. Sending the same key again returns the
    same turn and starts nothing new, so a client may retry freely.
    """
    with logs.bind(conversation_id=conversation_id):
        turn, created = await control(request).post_message(conversation_id, text=body.text, idempotency_key=idempotency_key)
        log.info("message accepted", extra={"turn_id": turn["turn_id"], "new": created})
        return JSONResponse(turn, status_code=202 if created else 200)


@app.get("/conversations/{conversation_id}/events")
async def conversation_events(
    request: Request,
    conversation_id: str,
    last_event_id: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
    after: str | None = None,
) -> StreamingResponse:
    """Server-sent events for the conversation, for as long as the client stays connected.

    Each event's ID is its position in the Redis stream. A client that
    reconnects with ``Last-Event-ID`` (browsers do this by themselves)
    continues from exactly the next event: nothing is missed and nothing is
    repeated. ``?after=`` does the same for clients that cannot set headers.
    """
    if await asyncio.to_thread(control(request).conversation, conversation_id) is None:
        raise HTTPException(404, detail={"error": "not_found"})
    cursor = last_event_id or after or "0"
    if cursor != "0" and not STREAM_ID.match(cursor):
        raise HTTPException(400, detail={"error": "invalid_last_event_id"})

    async def stream() -> AsyncIterator[str]:
        position = cursor
        wait_ms = int(settings.events_wait_seconds * 1000)
        yield "retry: 1000\n\n"  # how long a browser waits before reconnecting
        block_ms: int | None = None  # the first read returns everything already there, at once
        while not await request.is_disconnected():
            try:
                batch = await events.read(conversation_id, after=position, block_ms=block_ms)
            except Exception:
                # A failed read must not end the stream: the client would see a dropped connection.
                # Nothing is lost, because the next read asks again from the same position.
                log.warning("event read failed; retrying", extra={"conversation_id": conversation_id}, exc_info=True)
                batch = []
                await asyncio.sleep(0.5)
            block_ms = wait_ms
            if not batch:
                yield ": keep-alive\n\n"
            for event in batch:
                position = event["id"]
                yield f"id: {event['id']}\nevent: {event['type']}\ndata: {json.dumps(event)}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/turns/{turn_id}")
async def get_turn(request: Request, turn_id: str) -> dict:
    found = await asyncio.to_thread(control(request).turn, turn_id)
    if found is None:
        raise HTTPException(404, detail={"error": "not_found"})
    return found


@app.post("/turns/{turn_id}/cancel", status_code=202)
async def cancel_turn(request: Request, turn_id: str) -> dict:
    """Interrupt a turn. It stops within a moment, also in the middle of a reply, and ends as ``cancelled``.

    What the turn had done so far is kept: the next message continues from it.
    """
    with logs.bind(turn_id=turn_id):
        turn = await control(request).cancel_turn(turn_id)
        log.info("cancel requested")
        return turn


# ---------------------------------------------------------------- payment requests


@app.get("/payment-requests/{request_id}")
async def get_payment_request(request: Request, request_id: str) -> dict:
    """The request, the bill's status, the methods the customer may pay with, and every state change so far."""
    found = await asyncio.to_thread(control(request).payment_request, request_id)
    if found is None:
        raise HTTPException(404, detail={"error": "not_found"})
    return found


@app.post("/payment-requests/{request_id}/decision")
async def decide(request: Request, request_id: str, body: Decision) -> dict:
    """The customer's approve or decline. This, and nothing a model says, is what allows a charge."""
    with logs.bind(payment_request_id=request_id):
        result = await control(request).decide(
            request_id, decision=body.decision, amount_cents=body.amount_cents, payment_method_id=body.payment_method_id,
            conversation_id=body.conversation_id,
        )  # fmt: skip
        log.info("payment decision", extra={"decision": body.decision, "status": result["status"]})
        return result


# ---------------------------------------------------------------- operator


@app.post("/admin/payment-requests/{request_id}/resolve")
async def resolve(request: Request, request_id: str, body: Resolution) -> dict:
    """A person closes a request that was parked because its outcome could not be determined."""
    with logs.bind(payment_request_id=request_id):
        result = await control(request).resolve(request_id, outcome=body.outcome, note=body.note)
        log.info("payment resolved by operator", extra={"outcome": body.outcome})
        return result


@app.post("/admin/sweep", status_code=202)
async def sweep(request: Request) -> dict:
    """Run the expiry sweep now instead of waiting for its schedule."""
    return {"workflow_id": await control(request).sweep()}
