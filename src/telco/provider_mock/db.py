"""Storage for the mock payment provider, and the idempotency rule.

This is the *downstream* side of durable execution. Our workflow engine
records a step's result once, but it can make the step's HTTP call more than
once. What makes the repeat harmless is here: the idempotency key and the
charge are written in ONE transaction, with the key as a primary key.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

SCHEMA = """
CREATE TABLE IF NOT EXISTS idempotency_keys (
    key          text PRIMARY KEY,
    endpoint     text NOT NULL,
    request_hash text NOT NULL,
    status_code  integer,
    response     jsonb,
    created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS charges (
    charge_id       text PRIMARY KEY,
    customer_ref    text NOT NULL,
    payment_method  text NOT NULL,
    amount_cents    integer NOT NULL,
    currency        text NOT NULL,
    reference       text NOT NULL,
    status          text NOT NULL,
    idempotency_key text UNIQUE,
    created_at      timestamptz NOT NULL DEFAULT now()
);
"""

TABLES = ("charges", "idempotency_keys")


async def open_pool(dsn: str) -> AsyncConnectionPool:
    pool = AsyncConnectionPool(dsn, min_size=1, max_size=10, open=False, kwargs={"row_factory": dict_row})
    await pool.open()
    async with pool.connection() as conn:
        # Two processes starting at once would race on CREATE TABLE IF NOT EXISTS.
        await conn.execute("SELECT pg_advisory_xact_lock(7310002)")
        await conn.execute(SCHEMA)
    return pool


@dataclass
class Outcome:
    """What a write endpoint answers: an HTTP status and a JSON body."""

    status_code: int
    body: dict[str, Any]
    replayed: bool = False


def request_hash(body: Any) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()


async def run_idempotent(
    pool: AsyncConnectionPool,
    *,
    key: str,
    endpoint: str,
    body: Any,
    work: Callable[[AsyncConnection], Awaitable[Outcome]],
) -> Outcome:
    """Do ``work`` at most once per key; later calls get the first answer back.

    Everything happens in one transaction:

    1. Try to insert the key. The primary key makes this the arbiter.
    2. If the insert won, do the business write and store the answer beside the key.
    3. If the key was already there, return the stored answer and do nothing.

    Two calls racing with the same key: the second ``INSERT`` blocks on the
    first transaction's row lock. If the first commits, the second sees the
    conflict and replays. If the first rolls back, the second proceeds.

    A declined card is stored too, so the same key always gets the same answer.
    """
    digest = request_hash(body)
    async with pool.connection() as conn, conn.transaction():
        cur = await conn.execute(
            "INSERT INTO idempotency_keys (key, endpoint, request_hash) VALUES (%s, %s, %s) "
            "ON CONFLICT (key) DO NOTHING RETURNING key",
            (key, endpoint, digest),
        )
        if await cur.fetchone() is None:
            cur = await conn.execute(
                "SELECT endpoint, request_hash, status_code, response FROM idempotency_keys WHERE key = %s", (key,)
            )
            stored = await cur.fetchone()
            assert stored is not None
            if stored["endpoint"] != endpoint or stored["request_hash"] != digest:
                # Same key, different request: a caller bug, never a silent replay.
                return Outcome(422, {"error": "idempotency_key_reused", "first_used_for": stored["endpoint"]})
            return Outcome(stored["status_code"], stored["response"], replayed=True)

        outcome = await work(conn)
        await conn.execute(
            "UPDATE idempotency_keys SET status_code = %s, response = %s WHERE key = %s",
            (outcome.status_code, Jsonb(outcome.body), key),
        )
        return outcome
