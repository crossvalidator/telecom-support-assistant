"""Postgres access: a pool of connections and a few small helpers. All of it is async.

A call here waits without holding a thread, so the number of database calls
in progress is limited by the pool's connections and by nothing else.
"""

from __future__ import annotations

import asyncio
import weakref
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from .config import settings

Connection = AsyncConnection[dict[str, Any]]

# One pool per event loop: a connection can only be used on the loop it was opened on. A process has
# one loop, so one pool. The tests run each test on a loop of its own.
_pools: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Future[AsyncConnectionPool]] = weakref.WeakKeyDictionary()


async def _open() -> AsyncConnectionPool:
    opened = AsyncConnectionPool(
        settings.database_url, min_size=1, max_size=settings.db_pool_size, timeout=settings.db_pool_timeout_seconds,
        kwargs={"row_factory": dict_row}, open=False,
    )  # fmt: skip
    await opened.open()
    return opened


async def pool() -> AsyncConnectionPool:
    loop = asyncio.get_running_loop()
    if loop not in _pools:
        _pools[loop] = asyncio.ensure_future(_open())  # callers that arrive while it opens wait for the same pool
    return await _pools[loop]


async def close() -> None:
    opening = _pools.pop(asyncio.get_running_loop(), None)
    if opening is not None:
        await (await opening).close()


@asynccontextmanager
async def transaction() -> AsyncIterator[Connection]:
    """One transaction: committed when the block ends, rolled back if it raises or is interrupted."""
    async with (await pool()).connection() as conn:
        yield conn


async def fetch_one(conn: Connection, sql: str, params: Any = None) -> dict[str, Any] | None:
    """Run a statement on a connection the caller holds, and return its first row."""
    return await (await conn.execute(sql, params)).fetchone()


async def fetch_all(conn: Connection, sql: str, params: Any = None) -> list[dict[str, Any]]:
    return await (await conn.execute(sql, params)).fetchall()


async def query(sql: str, params: Any = None) -> list[dict[str, Any]]:
    async with transaction() as conn:
        return await fetch_all(conn, sql, params)


async def query_one(sql: str, params: Any = None) -> dict[str, Any] | None:
    async with transaction() as conn:
        return await fetch_one(conn, sql, params)


async def execute(sql: str, params: Any = None) -> int:
    """Run a statement and return how many rows it changed."""
    async with transaction() as conn:
        return (await conn.execute(sql, params)).rowcount


async def apply_schema() -> None:
    """Create every table that does not exist yet. Safe to run on every start."""
    sql = (Path(settings.sql_dir) / "schema.sql").read_text()
    async with await AsyncConnection.connect(settings.database_url, autocommit=True) as conn:
        # Two processes may start together; the lock makes them apply the schema one after the other.
        await conn.execute("SELECT pg_advisory_lock(7310001)")
        try:
            await conn.execute(sql)
        finally:
            await conn.execute("SELECT pg_advisory_unlock(7310001)")
