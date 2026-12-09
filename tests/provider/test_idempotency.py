"""The provider charges once per idempotency key, whatever the caller does."""

import asyncio
import uuid

CHARGE = {"customer_ref": "C1002", "payment_method": "C1002-PM1", "amount_cents": 42500, "reference": "B1005"}


def key() -> str:
    return str(uuid.uuid4())


async def charges(provider) -> list[dict]:
    return (await provider.get("/admin/state")).json()["charges"]


async def test_a_charge_is_made_and_returned(provider):
    reply = await provider.post("/charges", json=CHARGE, headers={"Idempotency-Key": key()})
    assert reply.status_code == 201
    assert reply.json()["status"] == "succeeded"
    assert reply.json()["amount_cents"] == 42500
    assert reply.headers["Idempotent-Replayed"] == "false"


async def test_the_same_key_twice_is_one_charge(provider):
    k = key()
    first = await provider.post("/charges", json=CHARGE, headers={"Idempotency-Key": k})
    second = await provider.post("/charges", json=CHARGE, headers={"Idempotency-Key": k})
    assert second.status_code == 201
    assert second.json() == first.json()
    assert second.headers["Idempotent-Replayed"] == "true"
    assert len(await charges(provider)) == 1


async def test_ten_calls_at_once_with_one_key_are_one_charge(provider):
    k = key()
    replies = await asyncio.gather(
        *(provider.post("/charges", json=CHARGE, headers={"Idempotency-Key": k}) for _ in range(10))
    )
    assert {r.status_code for r in replies} == {201}
    assert len({r.json()["charge_id"] for r in replies}) == 1
    assert len(await charges(provider)) == 1


async def test_different_keys_are_different_charges(provider):
    await provider.post("/charges", json=CHARGE, headers={"Idempotency-Key": key()})
    await provider.post("/charges", json=CHARGE, headers={"Idempotency-Key": key()})
    assert len(await charges(provider)) == 2


async def test_a_key_reused_for_another_request_is_refused(provider):
    k = key()
    await provider.post("/charges", json=CHARGE, headers={"Idempotency-Key": k})
    reply = await provider.post("/charges", json={**CHARGE, "amount_cents": 1}, headers={"Idempotency-Key": k})
    assert reply.status_code == 422
    assert reply.json()["error"] == "idempotency_key_reused"
    assert len(await charges(provider)) == 1


async def test_a_charge_without_a_key_is_refused(provider):
    reply = await provider.post("/charges", json=CHARGE)
    assert reply.status_code == 422
    assert await charges(provider) == []


async def test_lookup_by_key(provider):
    k = key()
    made = await provider.post("/charges", json=CHARGE, headers={"Idempotency-Key": k})
    found = await provider.get(f"/charges/by-key/{k}")
    assert found.status_code == 200
    assert found.json() == made.json()
    assert (await provider.get(f"/charges/by-key/{key()}")).status_code == 404
