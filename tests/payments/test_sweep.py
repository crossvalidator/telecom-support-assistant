"""The sweep: requests nobody answered are closed, and approvals left stranded are picked up."""

import asyncio

import pytest

from telco.control import Refused

from .helpers import C1002_AMOUNT, approve, bill_status, created, event_types, moves, new_conversation, open_request, provider_state, result, settled


async def test_a_request_nobody_answers_expires(control, provider):
    conversation_id = await new_conversation()
    request_id = await created(control, conversation_id=conversation_id, ttl_seconds=0.3)
    await asyncio.sleep(0.5)

    # Its time is up but the sweep has not run: an approval is already refused.
    with pytest.raises(Refused, match="expired"):
        await approve(control, request_id)

    swept = await result(control, await control.sweep())
    assert swept["expired"] == [request_id]
    assert ((await control.payment_request(request_id))["status"], await bill_status()) == ("expired", "Overdue")
    assert await moves(control, request_id) == ["awaiting_approval", "expired"]
    assert await event_types(conversation_id) == ["payment_request", "payment_result"]
    with pytest.raises(Refused, match="not_awaiting_approval"):
        await approve(control, request_id)
    assert (await provider_state(provider))["charges"] == []
    # The customer can come back later and start again.
    assert (await open_request(control))["outcome"] == "created"


async def test_the_sweep_leaves_a_request_that_still_has_time(control):
    request_id = await created(control)
    swept = await result(control, await control.sweep())
    assert swept == {"expired": [], "stranded": []}
    assert (await control.payment_request(request_id))["status"] == "awaiting_approval"


async def test_an_approval_whose_job_was_never_enqueued_is_picked_up(control, provider):
    """As if the API died between recording the approval and enqueuing the job."""
    request_id = await created(control)
    await control._decide(request_id, "approve", C1002_AMOUNT, "C1002-PM1")
    assert (await control.payment_request(request_id))["status"] == "approved"
    await asyncio.sleep(1.2)  # longer than STRANDED_AFTER_SECONDS in the test worker

    swept = await result(control, await control.sweep())
    assert swept["stranded"] == [request_id]
    assert (await settled(control, request_id))["status"] == "paid"
    # Sweeping again, and approving again, start nothing new.
    await result(control, await control.sweep())
    await approve(control, request_id)
    assert len((await provider_state(provider))["charges"]) == 1
