"""Postgres access: one connection pool per process and a few small helpers.

Calls here block. Code that runs on an event loop wraps them in
``asyncio.to_thread`` so one slow query never holds up other work.
"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from .config import settings

_pool: ConnectionPool | None = None


def pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        _pool = ConnectionPool(settings.database_url, min_size=1, max_size=10, kwargs={"row_factory": dict_row}, open=True)
    return _pool


def close() -> None:
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


@contextmanager
def transaction() -> Iterator[psycopg.Connection[dict[str, Any]]]:
    """One transaction: committed when the block ends, rolled back if it raises."""
    with pool().connection() as conn:
        yield conn


def query(sql: str, params: Any = None) -> list[dict[str, Any]]:
    with transaction() as conn:
        return conn.execute(sql, params).fetchall()


def query_one(sql: str, params: Any = None) -> dict[str, Any] | None:
    with transaction() as conn:
        return conn.execute(sql, params).fetchone()


def execute(sql: str, params: Any = None) -> int:
    """Run a statement and return how many rows it changed."""
    with transaction() as conn:
        return conn.execute(sql, params).rowcount


def apply_schema() -> None:
    """Create every table that does not exist yet. Safe to run on every start."""
    sql = (Path(settings.sql_dir) / "schema.sql").read_text()
    with psycopg.connect(settings.database_url, autocommit=True) as conn:
        # Two processes may start together; the lock makes them apply the schema one after the other.
        conn.execute("SELECT pg_advisory_lock(7310001)")
        try:
            conn.execute(sql)
        finally:
            conn.execute("SELECT pg_advisory_unlock(7310001)")
