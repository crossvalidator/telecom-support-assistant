"""From the customer's decision to a verified outcome, including every way the provider can misbehave."""

import asyncio

import pytest

from telco import db
from telco.control import Refused
from telco.ids import child_id, step_key

from .helpers import (
    C1002_AMOUNT,
    approve,
    bill_status,
    created,
    event_types,
    fault,
    moves,
    new_conversation,
    open_request,
    provider_state,
    settled,
    step_names,
)

# ---------------------------------------------------------------- the decision


async def test_approve_charges_once_and_the_bill_is_paid(control, provider):
    conversation_id = await new_conversation()
    request_id = await created(control, conversation_id=conversation_id)
    await approve(control, request_id, method="C1002-PM2")
    result = await settled(control, request_id)

    assert (result["status"], result["bill_status"]) == ("paid", "Paid")
    assert await bill_status() == "Paid"
    state = await provider_state(provider)
    assert len(state["charges"]) == 1
    charge = state["charges"][0]
    assert (charge["amount_cents"], charge["reference"], charge["payment_method"]) == (C1002_AMOUNT, "B1005", "C1002-PM2")
    # The key the provider saw is computed from the request ID, never random.
    assert charge["idempotency_key"] == step_key(request_id, "charge")
    assert result["provider_charge_id"] == charge["charge_id"]
    assert await moves(control, request_id) == ["awaiting_approval", "approved", "charging", "paid"]
    assert await event_types(conversation_id) == ["payment_request", "payment_progress", "payment_result"]


async def test_approving_twice_charges_once(control, provider):
    request_id = await created(control)
    await asyncio.gather(approve(control, request_id), approve(control, request_id))
    await settled(control, request_id)
    again = await approve(control, request_id)  # and once more after it is paid
    assert again["status"] == "paid"
    assert len((await provider_state(provider))["charges"]) == 1
    assert (await moves(control, request_id)).count("approved") == 1


async def test_decline_closes_the_request_and_charges_nothing(control, provider):
    conversation_id = await new_conversation()
    request_id = await created(control, conversation_id=conversation_id)
    await control.decide(request_id, decision="decline", amount_cents=C1002_AMOUNT)
    result = await settled(control, request_id)
    assert (result["status"], await bill_status()) == ("declined", "Overdue")
    assert (await provider_state(provider))["charges"] == []
    assert await event_types(conversation_id) == ["payment_request", "payment_result"]
    # Declining twice is harmless; approving afterwards is refused.
    await control.decide(request_id, decision="decline", amount_cents=C1002_AMOUNT)
    with pytest.raises(Refused, match="not_awaiting_approval"):
        await approve(control, request_id)
    # The bill is overdue again, so the customer can start over.
    assert (await open_request(control))["outcome"] == "created"


async def test_approve_and_decline_at_once_only_one_wins(control, provider):
    request_id = await created(control)
    outcomes = await asyncio.gather(
        approve(control, request_id),
        control.decide(request_id, decision="decline", amount_cents=C1002_AMOUNT),
        return_exceptions=True,
    )
    assert sum(isinstance(o, Refused) for o in outcomes) == 1
    result = await settled(control, request_id)
    charges = len((await provider_state(provider))["charges"])
    assert (result["status"], await bill_status(), charges) in {("paid", "Paid", 1), ("declined", "Overdue", 0)}


async def test_a_decision_that_does_not_match_the_request_is_refused(control, provider):
    request_id = await created(control)
    with pytest.raises(Refused, match="amount_mismatch"):
        await approve(control, request_id, amount=1)
    with pytest.raises(Refused, match="payment_method_not_usable"):
        await approve(control, request_id, method="C1001-PM1")  # another customer's card
    with pytest.raises(Refused, match="payment_method_not_usable"):
        await control.decide(request_id, decision="approve", amount_cents=C1002_AMOUNT)  # no method named
    await db.execute("UPDATE telecom.payment_methods SET expiration_date = '01/2025' WHERE payment_method_id = 'C1002-PM1'")
    with pytest.raises(Refused, match="payment_method_not_usable"):
        await approve(control, request_id, method="C1002-PM1")  # expired by the scenario clock
    with pytest.raises(Refused, match="not_found"):
        await approve(control, "00000000-0000-4000-8000-000000000000")
    assert await moves(control, request_id) == ["awaiting_approval"]
    assert (await provider_state(provider))["charges"] == []


# ---------------------------------------------------------------- the provider misbehaves


async def test_a_declined_card_fails_the_request_and_the_bill_is_overdue_again(control, provider):
    await fault(provider, "charges.create", decline=True)
    request_id = await created(control)
    await approve(control, request_id)
    result = await settled(control, request_id)
    assert (result["status"], result["reason"], await bill_status()) == ("failed", "card_declined", "Overdue")
    assert (await provider_state(provider))["charges"] == []
    # A new request is a new attempt with a new key, so it can succeed.
    await provider.delete("/admin/faults")
    second = await created(control)
    await approve(control, second, method="C1002-PM2")
    assert (await settled(control, second))["status"] == "paid"


async def test_the_provider_fails_twice_then_works(control, provider):
    await fault(provider, "charges.create", fail_next=2)
    request_id = await created(control)
    await approve(control, request_id)
    result = await settled(control, request_id)
    assert result["status"] == "paid"
    state = await provider_state(provider)
    # Three calls, all with the same key, one charge. The retries happened inside the one saved step.
    assert (state["calls"]["charges.create"], len(state["charges"])) == (3, 1)
    assert (await step_names(child_id(request_id, "settle"))).count("charge") == 1


async def test_charged_but_the_answer_never_arrives(control, provider):
    """Every attempt times out, yet the first one did charge. The workflow asks instead of guessing."""
    await fault(provider, "charges.create", hang_after_success_ms=1500)
    request_id = await created(control)
    await approve(control, request_id)
    result = await settled(control, request_id)
    assert (result["status"], result["bill_status"]) == ("paid", "Paid")
    state = await provider_state(provider)
    assert (state["calls"]["charges.create"], state["calls"]["charges.lookup"], len(state["charges"])) == (3, 1, 1)
    assert "find_charge" in await step_names(child_id(request_id, "settle"))


async def test_the_provider_is_down_for_one_round_then_back(control, provider):
    await fault(provider, "charges.create", fail_next=3)  # exactly the first round's attempts
    conversation_id = await new_conversation()
    request_id = await created(control, conversation_id=conversation_id)
    await approve(control, request_id)
    result = await settled(control, request_id)
    assert result["status"] == "paid"
    assert len((await provider_state(provider))["charges"]) == 1
    # The customer was told it is taking longer, between the rounds.
    assert (await event_types(conversation_id)).count("payment_progress") == 2


async def test_the_provider_never_saw_the_charge_so_nothing_was_charged(control, provider):
    """Charging fails in every round, but the provider answers the lookup: it never saw our key."""
    await fault(provider, "charges.create", fail_next=99)
    request_id = await created(control)
    await approve(control, request_id)
    result = await settled(control, request_id)
    assert (result["status"], result["reason"], await bill_status()) == ("failed", "provider_unavailable", "Overdue")
    assert (await provider_state(provider))["charges"] == []


async def test_the_provider_cannot_be_reached_at_all_so_a_person_decides(control, provider, api):
    await fault(provider, "charges.create", fail_next=99)
    await fault(provider, "charges.lookup", fail_next=99)
    request_id = await created(control)
    await approve(control, request_id)
    result = await settled(control, request_id)
    # We cannot tell whether money moved, so nothing is undone and the bill stays where it is.
    assert (result["status"], result["reason"], await bill_status()) == ("needs_attention", "charge_outcome_unknown", "Awaiting Payment")
    # A parked request still counts as open: no second payment can start beside it.
    assert (await open_request(control))["reason"] == "another_request_open"

    # A person looks at the provider, finds no charge, and closes it.
    assert (await api.post(f"/admin/payment-requests/{request_id}/resolve", json={"outcome": "failed", "note": "no charge at provider"})).status_code == 200
    assert await bill_status() == "Overdue"
    assert (await moves(control, request_id))[-2:] == ["needs_attention", "failed"]
    assert (await api.post(f"/admin/payment-requests/{request_id}/resolve", json={"outcome": "paid", "note": "again"})).status_code == 409


# ---------------------------------------------------------------- the bill changes underneath us


async def test_a_bill_that_changed_after_the_request_is_not_charged(control, provider):
    request_id = await created(control)
    await db.execute("UPDATE telecom.bills SET total_due = 400 WHERE bill_id = 'B1005'")
    await approve(control, request_id)
    result = await settled(control, request_id)
    assert (result["status"], result["reason"]) == ("failed", "bill_changed")
    assert (await provider_state(provider))["charges"] == []


async def test_charged_for_a_bill_that_can_no_longer_be_marked_paid(control, provider):
    await fault(provider, "charges.create", latency_ms=600)
    request_id = await created(control)
    await approve(control, request_id)
    await asyncio.sleep(0.3)  # the charge is in flight
    await db.execute("UPDATE telecom.bills SET status = 'Disputed' WHERE bill_id = 'B1005'")
    result = await settled(control, request_id)
    # The money was taken. No automatic refund: the request is parked with the charge ID for a person.
    assert (result["status"], result["reason"]) == ("needs_attention", "charged_but_bill_not_awaiting_payment")
    assert result["provider_charge_id"] and await bill_status() == "Disputed"
