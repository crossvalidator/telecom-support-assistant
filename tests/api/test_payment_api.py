"""The payment endpoints, over HTTP."""

from tests.payments.helpers import C1002_AMOUNT, bill_status, created, settled


async def test_get_shows_the_request_its_methods_and_its_history(api, control):
    request_id = await created(control)
    body = (await api.get(f"/payment-requests/{request_id}")).json()
    assert (body["status"], body["amount_cents"], body["bill_status"]) == ("awaiting_approval", C1002_AMOUNT, "Awaiting Payment")
    assert [m["payment_method_id"] for m in body["payment_methods"]] == ["C1002-PM1", "C1002-PM2"]
    assert [h["to_status"] for h in body["history"]] == ["awaiting_approval"]
    assert (await api.get("/payment-requests/00000000-0000-4000-8000-000000000000")).status_code == 404


async def test_approve_over_http_pays_the_bill(api, control, provider):
    request_id = await created(control)
    reply = await api.post(
        f"/payment-requests/{request_id}/decision",
        json={"decision": "approve", "amount_cents": C1002_AMOUNT, "payment_method_id": "C1002-PM1"},
    )
    assert (reply.status_code, reply.json()["status"]) == (200, "approved")
    assert (await settled(control, request_id))["status"] == "paid"
    assert await bill_status() == "Paid"
    final = (await api.get(f"/payment-requests/{request_id}")).json()
    assert [h["to_status"] for h in final["history"]] == ["awaiting_approval", "approved", "charging", "paid"]
    assert [h["actor"] for h in final["history"]] == ["agent", "customer", "workflow", "workflow"]


async def test_refusals_have_a_status_and_a_reason(api, control, provider):
    request_id = await created(control)
    url = f"/payment-requests/{request_id}/decision"
    wrong_amount = await api.post(url, json={"decision": "approve", "amount_cents": 1, "payment_method_id": "C1002-PM1"})
    assert (wrong_amount.status_code, wrong_amount.json()["error"]) == (409, "amount_mismatch")
    wrong_method = await api.post(url, json={"decision": "approve", "amount_cents": C1002_AMOUNT, "payment_method_id": "C1001-PM1"})
    assert (wrong_method.status_code, wrong_method.json()["error"]) == (422, "payment_method_not_usable")
    assert (await api.post(url, json={"decision": "maybe", "amount_cents": C1002_AMOUNT})).status_code == 422
    declined = await api.post(url, json={"decision": "decline", "amount_cents": C1002_AMOUNT})
    assert (declined.status_code, declined.json()["status"]) == (200, "declined")
    late = await api.post(url, json={"decision": "approve", "amount_cents": C1002_AMOUNT, "payment_method_id": "C1002-PM1"})
    assert (late.status_code, late.json()["error"]) == (409, "not_awaiting_approval")
