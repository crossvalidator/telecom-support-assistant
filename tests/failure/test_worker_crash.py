"""Kill the worker for real (SIGKILL) and check what a restart does."""

import asyncio

from telco.ids import child_id
from tests.payments.helpers import approve, bill_status, created, fault, moves, provider_state, settled, step_names, workflow_row


async def test_worker_dies_after_the_provider_charged(control, provider, workers):
    # A long HTTP timeout: in this test the worker dies waiting, it does not time out.
    workers.restart(PROVIDER_HTTP_TIMEOUT_SECONDS=30)
    # The provider will charge, commit, and then sit on the answer.
    await fault(provider, "charges.create", hang_after_success_ms=20_000, hang_next=1)
    request_id = await created(control)
    await approve(control, request_id)

    # Wait until the provider really has the charge, then kill the worker while it is still waiting.
    for _ in range(200):
        if (await provider_state(provider))["charges"]:
            break
        await asyncio.sleep(0.05)
    assert len((await provider_state(provider))["charges"]) == 1
    workers.kill()

    # What Postgres knows at this moment: the request is "charging", the workflow is
    # still PENDING, and there is no saved result for the charge step. Nobody recorded that it happened.
    settle = child_id(request_id, "settle")
    assert (await control.payment_request(request_id))["status"] == "charging"
    assert await bill_status() == "Awaiting Payment"
    assert (await workflow_row(settle))["status"] == "PENDING"
    assert "begin_charge" in await step_names(settle) and "charge" not in await step_names(settle)

    # Restart with the same executor ID. Nothing tells it about the request; it finds the row itself.
    workers.restart()
    result = await settled(control, request_id)
    assert (result["status"], result["bill_status"]) == ("paid", "Paid")

    state = await provider_state(provider)
    # The charge was called twice with the same key and made once.
    assert (state["calls"]["charges.create"], len(state["charges"])) == (2, 1)
    assert await workflow_row(settle) == {"status": "SUCCESS", "recovery_attempts": 2}
    assert await moves(control, request_id) == ["awaiting_approval", "approved", "charging", "paid"]


async def test_an_approval_given_while_the_worker_is_down_is_not_lost(control, provider, workers):
    request_id = await created(control)
    workers.kill()

    # The API still accepts the decision: it only writes rows.
    approved = await approve(control, request_id)
    assert approved["status"] == "approved"
    await asyncio.sleep(0.5)
    assert (await control.payment_request(request_id))["status"] == "approved"
    assert (await provider_state(provider))["charges"] == []

    workers.restart()
    assert (await settled(control, request_id))["status"] == "paid"
    assert len((await provider_state(provider))["charges"]) == 1
