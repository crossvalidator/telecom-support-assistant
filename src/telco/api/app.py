"""The HTTP API. It writes rows and reads rows; the worker does the work.

This process never runs a workflow and never calls a model.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from .. import db
from ..config import settings
from ..control import Control, Refused
from ..observability import logs
from .schemas import Decision, Resolution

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
app = FastAPI(title="Telecom support assistant", lifespan=lifespan)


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
            request_id, decision=body.decision, amount_cents=body.amount_cents, payment_method_id=body.payment_method_id
        )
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
