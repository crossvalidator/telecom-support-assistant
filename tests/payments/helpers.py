"""Small helpers the payment tests share."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

from telco import db, events
from telco.ids import child_id

C1002_AMOUNT = 42500  # bill B1005: $425.00


async def result(control, workflow_id: str, timeout: float = 30) -> Any:
    return await asyncio.wait_for(control.result(workflow_id), timeout)


async def new_conversation() -> str:
    conversation_id = str(uuid.uuid4())
    await db.execute("INSERT INTO support.conversations (conversation_id, customer_id) VALUES (%s, 'C1002')", (conversation_id,))
    return conversation_id


async def open_request(control, customer_id: str = "C1002", bill_id: str = "B1005", **options: Any) -> dict[str, Any]:
    """Run ``request_payment`` and return what it returned."""
    request_id = await control.request_payment(customer_id=customer_id, bill_id=bill_id, **options)
    return await result(control, request_id)


async def created(control, **options: Any) -> str:
    """Open a request for C1002's overdue bill and return its ID."""
    outcome = await open_request(control, **options)
    assert outcome["outcome"] == "created", outcome
    return outcome["request"]["request_id"]


async def approve(control, request_id: str, method: str = "C1002-PM1", amount: int = C1002_AMOUNT) -> dict[str, Any]:
    return await control.decide(request_id, decision="approve", amount_cents=amount, payment_method_id=method)


async def settled(control, request_id: str, timeout: float = 30) -> dict[str, Any]:
    """Wait for the settle workflow of a request and return what it returned."""
    return await result(control, child_id(request_id, "settle"), timeout)


async def bill_status(bill_id: str = "B1005") -> str:
    return (await db.query_one("SELECT status FROM telecom.bills WHERE bill_id = %s", (bill_id,)))["status"]


async def moves(control, request_id: str) -> list[str]:
    """The states a request has been through, in order."""
    return [row["to_status"] for row in (await control.payment_request(request_id))["history"]]


async def fault(provider, endpoint: str, **settings: Any) -> None:
    assert (await provider.put(f"/admin/faults/{endpoint}", json=settings)).status_code == 200


async def provider_state(provider) -> dict[str, Any]:
    return (await provider.get("/admin/state")).json()


async def event_types(conversation_id: str) -> list[str]:
    """The payment events of a conversation, in order. (The agent's own turn events are tested in tests/agent.)"""
    return [event["type"] for event in await events.read(conversation_id) if event["type"].startswith("payment_")]


async def workflow_row(workflow_id: str) -> dict[str, Any] | None:
    return await db.query_one(
        "SELECT status, recovery_attempts FROM dbos.workflow_status WHERE workflow_uuid = %s", (workflow_id,)
    )


async def workflow_ended(workflow_id: str, timeout: float = 10) -> dict[str, Any]:
    """A workflow's row once it is no longer queued or running.

    A turn's workflow outlives its turn by a moment: after the reply is saved
    and the turn has ended, it checks whether to ask for a summary.
    """
    for _ in range(int(timeout / 0.05)):
        row = await workflow_row(workflow_id)
        if row is not None and row["status"] not in ("ENQUEUED", "PENDING"):
            return row
        await asyncio.sleep(0.05)
    raise TimeoutError(f"workflow {workflow_id} never ended: {row}")


async def step_names(workflow_id: str) -> list[str]:
    rows = await db.query(
        "SELECT function_name FROM dbos.operation_outputs WHERE workflow_uuid = %s ORDER BY function_id", (workflow_id,)
    )
    return [row["function_name"] for row in rows]
