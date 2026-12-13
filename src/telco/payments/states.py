"""The state machine of a payment request. Nothing else writes a request's status.

    awaiting_approval -> approved -> charging -> paid
            |               |           |-----> failed            (card declined, or nothing was charged)
            |               |           |-----> needs_attention   (we cannot tell what happened)
            |               |-----------------> failed            (the bill changed before the charge)
            |-----> declined
            |-----> expired
    needs_attention -> paid | failed                              (a person decided)

Every change is one conditional update (``... WHERE status = <expected>``), so
of two changes racing each other only one wins. The bill's status and a
history row are written in the same transaction as the request's.
"""

from __future__ import annotations

from typing import Any

from psycopg.types.json import Jsonb

from .. import db, telecom
from ..db import Connection

OPEN = ("awaiting_approval", "approved", "charging", "needs_attention")

MOVES = {
    ("awaiting_approval", "approved"),
    ("awaiting_approval", "declined"),
    ("awaiting_approval", "expired"),
    ("approved", "charging"),
    ("approved", "failed"),
    ("charging", "paid"),
    ("charging", "failed"),
    ("charging", "needs_attention"),
    ("needs_attention", "paid"),
    ("needs_attention", "failed"),
}

# What the bill becomes when its request reaches a state. A request that is still open leaves it Awaiting Payment.
BILL_STATUS = {"paid": "Paid", "declined": "Overdue", "expired": "Overdue", "failed": "Overdue"}


async def _history(conn: Connection, request_id: str, old: str | None, new: str, actor: str, workflow_id: str | None, detail: dict) -> None:
    await conn.execute(
        "INSERT INTO support.payment_request_events (request_id, from_status, to_status, actor, workflow_id, detail) "
        "VALUES (%s, %s, %s, %s, %s, %s)",
        (request_id, old, new, actor, workflow_id, Jsonb(detail)),
    )


async def get(request_id: str) -> dict[str, Any] | None:
    return await db.query_one("SELECT * FROM support.payment_requests WHERE request_id = %s", (request_id,))


async def open_request(customer_id: str) -> dict[str, Any] | None:
    """The customer's request that is still open, if any. The database allows at most one."""
    return await db.query_one(
        "SELECT * FROM support.payment_requests WHERE customer_id = %s AND status = ANY(%s)", (customer_id, list(OPEN))
    )


async def latest_request(customer_id: str) -> dict[str, Any] | None:
    """The customer's most recent request, open or closed."""
    return await db.query_one(
        "SELECT * FROM support.payment_requests WHERE customer_id = %s ORDER BY created_at DESC LIMIT 1", (customer_id,)
    )


async def history(request_id: str) -> list[dict[str, Any]]:
    return await db.query(
        "SELECT from_status, to_status, actor, workflow_id, detail, at FROM support.payment_request_events "
        "WHERE request_id = %s ORDER BY event_id",
        (request_id,),
    )


async def create(
    *, request_id: str, customer_id: str, bill_id: str, conversation_id: str | None, ttl_seconds: float,
    workflow_id: str | None = None,
) -> dict[str, Any]:  # fmt: skip
    """Open a payment request for an overdue bill, or say why not.

    Returns ``{"outcome": "created", "request": ...}`` or ``{"outcome": "refused", "reason": ...}``.
    Every check the policy asks for is made here, in the same transaction that
    writes the request, with the bill's row locked:

    * the bill exists and belongs to this customer
    * the bill is Overdue (the policy: never send a request for a bill that is not)
    * the customer has no other request open (the policy: one bill Awaiting Payment at a time)
    * the customer has a payment method that has not expired

    Calling it again with the same ``request_id`` returns the request already made.
    """
    async with db.transaction() as conn:
        existing = await db.fetch_one(conn, "SELECT * FROM support.payment_requests WHERE request_id = %s", (request_id,))
        if existing is not None:
            return {"outcome": "created", "request": existing}

        bill = await db.fetch_one(conn, "SELECT * FROM telecom.bills WHERE bill_id = %s FOR UPDATE", (bill_id,))
        if bill is None or bill["customer_id"] != customer_id:
            # The same answer for "no such bill" and "someone else's bill": say nothing about other customers.
            return {"outcome": "refused", "reason": "bill_not_found"}
        other = await db.fetch_one(
            conn,
            "SELECT request_id, bill_id, status FROM support.payment_requests WHERE customer_id = %s AND status = ANY(%s)",
            (customer_id, list(OPEN)),
        )
        if other is not None:
            return {"outcome": "refused", "reason": "another_request_open", "open_request": other}
        if bill["status"] != "Overdue":
            return {"outcome": "refused", "reason": "bill_not_overdue", "bill_status": bill["status"]}
        methods = await telecom.payment_methods(customer_id)
        if not any(method["usable"] for method in methods):
            return {"outcome": "refused", "reason": "no_usable_payment_method"}

        request = await db.fetch_one(
            conn,
            "INSERT INTO support.payment_requests (request_id, customer_id, bill_id, conversation_id, amount_cents, "
            "status, expires_at) VALUES (%s, %s, %s, %s, %s, 'awaiting_approval', now() + make_interval(secs => %s)) "
            "RETURNING *",
            (request_id, customer_id, bill_id, conversation_id, telecom.to_cents(bill["total_due"]), ttl_seconds),
        )
        await conn.execute("UPDATE telecom.bills SET status = 'Awaiting Payment' WHERE bill_id = %s", (bill_id,))
        await _history(conn, request_id, None, "awaiting_approval", "agent", workflow_id, {"bill_id": bill_id})
        return {"outcome": "created", "request": request}


async def move(
    request_id: str,
    old: str,
    new: str,
    *,
    actor: str,
    workflow_id: str | None = None,
    detail: dict[str, Any] | None = None,
    conn: Connection | None = None,
    **fields: Any,
) -> bool:
    """Move a request from ``old`` to ``new``. Returns False, and changes nothing, if it is not in ``old``.

    ``fields`` are columns set along with the status: ``payment_method_id``,
    ``provider_charge_id``, ``reason``. Pass ``conn`` to make the move part of
    a transaction the caller already has open.
    """
    if (old, new) not in MOVES:
        raise ValueError(f"a payment request cannot go from {old} to {new}")
    unknown = set(fields) - {"payment_method_id", "provider_charge_id", "reason"}
    if unknown:
        raise ValueError(f"not columns a move may set: {sorted(unknown)}")

    async def run(conn: Connection) -> bool:
        assignments = "".join(f", {column} = %({column})s" for column in fields)
        row = await db.fetch_one(
            conn,
            f"UPDATE support.payment_requests SET status = %(new)s, updated_at = now(){assignments} "  # noqa: S608
            "WHERE request_id = %(request_id)s AND status = %(old)s RETURNING bill_id",
            {"new": new, "old": old, "request_id": request_id, **fields},
        )
        if row is None:
            return False
        if new in BILL_STATUS:
            # Only a bill that is still waiting for this payment is touched.
            await conn.execute(
                "UPDATE telecom.bills SET status = %s WHERE bill_id = %s AND status = 'Awaiting Payment'",
                (BILL_STATUS[new], row["bill_id"]),
            )
        await _history(conn, request_id, old, new, actor, workflow_id, {**(detail or {}), **fields})
        return True

    if conn is not None:
        return await run(conn)
    async with db.transaction() as own:
        return await run(own)


def public(request: dict[str, Any]) -> dict[str, Any]:
    """A request as plain data: what crosses a process boundary and what DBOS saves."""
    return {
        "request_id": str(request["request_id"]),
        "customer_id": request["customer_id"],
        "bill_id": request["bill_id"],
        "conversation_id": str(request["conversation_id"]) if request["conversation_id"] else None,
        "amount_cents": request["amount_cents"],
        "status": request["status"],
        "payment_method_id": request["payment_method_id"],
        "provider_charge_id": request["provider_charge_id"],
        "reason": request["reason"],
        "created_at": request["created_at"].isoformat(),
        "expires_at": request["expires_at"].isoformat(),
    }
