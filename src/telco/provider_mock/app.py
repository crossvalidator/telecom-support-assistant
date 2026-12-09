"""The mock payment provider: a separate FastAPI app with its own database.

It stands in for another company's payment system. The assistant can reach it
only over HTTP, the way it would reach a real provider. No money moves.

    POST /charges                 charge a payment method once per Idempotency-Key
    GET  /charges/by-key/{key}    "did my charge land?", asked after a timeout
    /admin/...                    failure injection and inspection, for tests and demos
"""

from __future__ import annotations

import logging
import os
import time
import uuid
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from psycopg import AsyncConnection
from pydantic import BaseModel, Field

from ..observability import logs, tracing
from .db import TABLES, Outcome, open_pool, run_idempotent
from .faults import ENDPOINTS, Fault, FaultInjector

log = logging.getLogger("telco.provider")
DEFAULT_DSN = "postgresql://postgres:postgres@localhost:5450/provider"

# The write endpoint requires this header. FastAPI answers 422 if it is missing.
IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=200)]


class ChargeRequest(BaseModel):
    customer_ref: str
    # A reference to a stored payment method, never card data.
    payment_method: str
    amount_cents: int = Field(gt=0)
    currency: str = "USD"
    reference: str = Field(description="What the charge is for, e.g. a bill ID.")


def _charge(row: dict) -> dict:
    return {k: row[k] for k in ("charge_id", "customer_ref", "payment_method", "amount_cents", "currency", "reference", "status")}


def create_app(dsn: str | None = None) -> FastAPI:
    dsn = dsn or os.environ.get("PROVIDER_DATABASE_URL", DEFAULT_DSN)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.pool = await open_pool(dsn)
        log.info("payment provider ready")
        yield
        await app.state.pool.close()

    app = FastAPI(title="Mock payment provider", lifespan=lifespan)
    app.state.faults = FaultInjector()
    faults: FaultInjector = app.state.faults

    @app.exception_handler(HTTPException)
    async def flat_errors(request: Request, exc: HTTPException) -> JSONResponse:
        # Errors look the same whether a handler raised them or returned them.
        body = exc.detail if isinstance(exc.detail, dict) else {"error": str(exc.detail)}
        return JSONResponse(body, status_code=exc.status_code)

    @app.middleware("http")
    async def log_requests(request: Request, call_next):
        started = time.perf_counter()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:
            if not request.url.path.startswith("/admin") and request.url.path != "/health":
                log.info(
                    "request",
                    extra={
                        "method": request.method,
                        "path": request.url.path,
                        "status": status,
                        "ms": round((time.perf_counter() - started) * 1000, 1),
                        "idempotency_key": request.headers.get("Idempotency-Key"),
                        "replayed": getattr(request.state, "replayed", None),
                    },
                )

    @app.get("/health")
    async def health() -> dict:
        return {"ok": True}

    @app.post("/charges", status_code=201)
    async def create_charge(request: Request, body: ChargeRequest, key: IdempotencyKey):
        """fault before -> idempotent work in one transaction -> fault after -> answer.

        The "after" fault runs once the transaction has committed, which is how
        "charged, but the answer never arrived" is produced.
        """
        fault = await faults.before("charges.create")

        async def work(conn: AsyncConnection) -> Outcome:
            if fault.decline:
                return Outcome(402, {"error": "card_declined", "payment_method": body.payment_method})
            cur = await conn.execute(
                "INSERT INTO charges (charge_id, customer_ref, payment_method, amount_cents, currency, reference, "
                "status, idempotency_key) VALUES (%s, %s, %s, %s, %s, %s, 'succeeded', %s) RETURNING *",
                (f"ch_{uuid.uuid4().hex[:16]}", body.customer_ref, body.payment_method, body.amount_cents,
                 body.currency, body.reference, key),
            )  # fmt: skip
            return Outcome(201, _charge(await cur.fetchone()))

        outcome = await run_idempotent(app.state.pool, key=key, endpoint="charges.create", body=body.model_dump(), work=work)
        request.state.replayed = outcome.replayed
        await faults.after("charges.create")
        return JSONResponse(
            outcome.body,
            status_code=outcome.status_code,
            headers={"Idempotent-Replayed": "true" if outcome.replayed else "false"},
        )

    @app.get("/charges/by-key/{key}")
    async def charge_by_key(key: str) -> dict:
        """What a caller asks after a timeout: did my charge land?

        Answers ``succeeded`` with the charge, ``declined``, or 404 if the
        provider never saw that key.
        """
        await faults.before("charges.lookup")
        async with app.state.pool.connection() as conn:
            cur = await conn.execute("SELECT * FROM charges WHERE idempotency_key = %s", (key,))
            row = await cur.fetchone()
            if row is not None:
                return _charge(row)
            cur = await conn.execute("SELECT status_code, response FROM idempotency_keys WHERE key = %s", (key,))
            seen = await cur.fetchone()
        if seen is not None and seen["status_code"] == 402:
            return {"status": "declined", **seen["response"]}
        raise HTTPException(404, detail={"error": "not_found"})

    # ---- admin: failure injection and inspection, for tests and the walkthrough ----

    @app.get("/admin/faults")
    async def list_faults() -> dict:
        return {"endpoints": list(ENDPOINTS), "active": faults.all()}

    @app.put("/admin/faults/{endpoint}")
    async def set_fault(endpoint: str, fault: Fault) -> dict:
        try:
            faults.set(endpoint, fault)
        except KeyError:
            raise HTTPException(404, detail={"error": "unknown_endpoint", "known": list(ENDPOINTS)})
        log.info("fault set", extra={"endpoint": endpoint, "fault": fault.model_dump()})
        return {endpoint: fault}

    @app.delete("/admin/faults")
    async def clear_faults() -> dict:
        faults.reset()
        return {"active": {}}

    @app.get("/admin/state")
    async def state() -> dict:
        """What really happened at the provider: how often each endpoint was called, and every charge."""
        async with app.state.pool.connection() as conn:
            cur = await conn.execute("SELECT * FROM charges ORDER BY created_at")
            return {"calls": dict(faults.calls), "charges": await cur.fetchall()}

    @app.post("/admin/reset")
    async def reset() -> dict:
        faults.reset()
        async with app.state.pool.connection() as conn:
            await conn.execute(f"TRUNCATE {', '.join(TABLES)} CASCADE")
        return {"reset": True}

    return app


logs.configure("provider")
tracing.configure("provider")
app = create_app()
tracing.instrument_app(app)
