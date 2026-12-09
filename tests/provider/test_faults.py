"""Each injected fault behaves as its name says, and the client sorts answers into retry or not."""

import uuid

import httpx
import pytest

from telco.payments import provider as client

CHARGE = {"customer_ref": "C1002", "payment_method": "C1002-PM1", "amount_cents": 42500, "reference": "B1005"}


def key() -> str:
    return str(uuid.uuid4())


async def fault(provider, endpoint: str, **settings) -> None:
    assert (await provider.put(f"/admin/faults/{endpoint}", json=settings)).status_code == 200


async def state(provider) -> dict:
    return (await provider.get("/admin/state")).json()


async def test_fail_next_fails_that_many_calls_before_any_work(provider):
    await fault(provider, "charges.create", fail_next=2)
    k = key()
    statuses = [(await provider.post("/charges", json=CHARGE, headers={"Idempotency-Key": k})).status_code for _ in range(3)]
    assert statuses == [503, 503, 201]
    now = await state(provider)
    assert now["calls"]["charges.create"] == 3
    assert len(now["charges"]) == 1


async def test_a_declined_card_is_an_answer_and_stays_the_answer(provider):
    await fault(provider, "charges.create", decline=True)
    k = key()
    first = await provider.post("/charges", json=CHARGE, headers={"Idempotency-Key": k})
    assert (first.status_code, first.json()["error"]) == (402, "card_declined")
    # Even after the fault is gone, the same key gets the same answer: a key means one attempt.
    await provider.delete("/admin/faults")
    again = await provider.post("/charges", json=CHARGE, headers={"Idempotency-Key": k})
    assert (again.status_code, again.headers["Idempotent-Replayed"]) == (402, "true")
    assert (await provider.get(f"/charges/by-key/{k}")).json()["status"] == "declined"
    assert (await state(provider))["charges"] == []


async def test_charged_but_the_answer_never_arrives(provider):
    """The dangerous case: the caller times out and cannot know the charge happened."""
    await fault(provider, "charges.create", hang_after_success_ms=3000, hang_next=1)
    k = key()
    with pytest.raises(httpx.ReadTimeout):
        await provider.post("/charges", json=CHARGE, headers={"Idempotency-Key": k}, timeout=0.5)
    # Asking by key finds it.
    found = await provider.get(f"/charges/by-key/{k}")
    assert found.json()["status"] == "succeeded"
    # Trying again with the same key returns that charge, and makes no second one.
    again = await provider.post("/charges", json=CHARGE, headers={"Idempotency-Key": k})
    assert again.json()["charge_id"] == found.json()["charge_id"]
    assert len((await state(provider))["charges"]) == 1


async def test_an_unknown_fault_name_is_refused(provider):
    assert (await provider.put("/admin/faults/charges.nope", json={})).status_code == 404


# ---- the client the workflows use ----


async def test_client_returns_a_charge(provider):
    reply = await client.charge(key=key(), customer_ref="C1002", payment_method="C1002-PM1", amount_cents=42500, reference="B1005")
    assert reply.ok and reply.body["status"] == "succeeded"


async def test_client_returns_a_decline_as_a_value(provider):
    await fault(provider, "charges.create", decline=True)
    reply = await client.charge(key=key(), customer_ref="C1002", payment_method="C1002-PM1", amount_cents=42500, reference="B1005")
    assert not reply.ok and reply.error == "card_declined"


async def test_client_raises_infra_error_on_a_503_and_on_a_timeout(provider):
    await fault(provider, "charges.create", fail_next=1)
    with pytest.raises(client.InfraError):
        await client.charge(key=key(), customer_ref="C1002", payment_method="C1002-PM1", amount_cents=42500, reference="B1005")
    await fault(provider, "charges.create", hang_after_success_ms=3000, hang_next=1)
    with pytest.raises(client.InfraError):
        await client.charge(key=key(), customer_ref="C1002", payment_method="C1002-PM1", amount_cents=42500, reference="B1005")


async def test_client_lookup_says_found_or_not_found(provider):
    k = key()
    await client.charge(key=k, customer_ref="C1002", payment_method="C1002-PM1", amount_cents=42500, reference="B1005")
    assert (await client.find_charge(k)).body["status"] == "succeeded"
    missing = await client.find_charge(key())
    assert not missing.ok and missing.error == "not_found"


def test_classify():
    assert client.classify(201, None) == "ok"
    assert client.classify(503, "injected_failure") == "infra"
    assert client.classify(429, None) == "infra"
    assert client.classify(402, "card_declined", {"card_declined"}) == "business"
    assert client.classify(402, "card_declined") == "contract"
    assert client.classify(422, "idempotency_key_reused") == "contract"
