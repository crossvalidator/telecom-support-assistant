"""Opening a payment request: every check the policy asks for is made in code."""

import asyncio
import uuid

from telco import db

from .helpers import C1002_AMOUNT, bill_status, event_types, moves, new_conversation, open_request, result, workflow_row


async def test_an_overdue_bill_gets_a_request(control, provider):
    conversation_id = await new_conversation()
    outcome = await open_request(control, conversation_id=conversation_id)

    assert outcome["outcome"] == "created"
    request = outcome["request"]
    assert (request["status"], request["amount_cents"], request["bill_id"]) == ("awaiting_approval", C1002_AMOUNT, "B1005")
    assert request["bill_status"] == await bill_status() == "Awaiting Payment"
    # The customer is shown the methods they may pay with.
    assert [m["payment_method_id"] for m in outcome["payment_methods"] if m["usable"]] == ["C1002-PM1", "C1002-PM2"]
    assert await moves(control, request["request_id"]) == ["awaiting_approval"]
    assert await event_types(conversation_id) == ["payment_request"]
    # While the customer decides, nothing is running: the workflow has finished.
    assert (await workflow_row(request["request_id"]))["status"] == "SUCCESS"
    assert (await provider.get("/admin/state")).json()["charges"] == []


async def test_a_bill_that_is_not_overdue_is_refused(control):
    issued = await open_request(control, customer_id="C1001", bill_id="B1002")
    assert (issued["outcome"], issued["reason"], issued["bill_status"]) == ("refused", "bill_not_overdue", "Issued")
    disputed = await open_request(control, customer_id="C1003", bill_id="B1006")
    assert (disputed["outcome"], disputed["reason"], disputed["bill_status"]) == ("refused", "bill_not_overdue", "Disputed")
    paid = await open_request(control, customer_id="C1002", bill_id="B1004")
    assert (paid["outcome"], paid["reason"]) == ("refused", "bill_not_overdue")
    assert await bill_status("B1002") == "Issued" and await bill_status("B1006") == "Disputed"
    assert await db.query("SELECT 1 FROM support.payment_requests") == []


async def test_another_customers_bill_looks_like_no_bill_at_all(control):
    theirs = await open_request(control, customer_id="C1001", bill_id="B1005")
    missing = await open_request(control, customer_id="C1001", bill_id="B9999")
    assert theirs == missing == {"outcome": "refused", "reason": "bill_not_found"}
    assert await bill_status() == "Overdue"


async def test_a_customer_has_one_open_request_at_a_time(control):
    await db.execute("UPDATE telecom.bills SET status = 'Overdue' WHERE bill_id = 'B1004'")  # a second overdue bill
    first = await open_request(control)
    second = await open_request(control, bill_id="B1004")
    assert (second["outcome"], second["reason"]) == ("refused", "another_request_open")
    # The refusal says which request is open, so the agent can point the customer at it.
    assert second["open_request"]["request_id"] == first["request"]["request_id"]
    assert await bill_status("B1004") == "Overdue"


async def test_two_requests_at_once_for_the_same_bill_make_one(control):
    first, second = await asyncio.gather(open_request(control), open_request(control))
    assert sorted(o["outcome"] for o in (first, second)) == ["created", "refused"]
    assert len(await db.query("SELECT 1 FROM support.payment_requests")) == 1


async def test_a_customer_with_no_usable_payment_method_is_refused(control):
    # By the scenario clock (February 2025) these have expired.
    await db.execute("UPDATE telecom.payment_methods SET expiration_date = '01/2025' WHERE customer_id = 'C1002'")
    outcome = await open_request(control)
    assert (outcome["outcome"], outcome["reason"]) == ("refused", "no_usable_payment_method")
    assert await bill_status() == "Overdue"


async def test_the_same_job_enqueued_twice_is_one_request(control):
    request_id = str(uuid.uuid4())
    await control.request_payment(customer_id="C1002", bill_id="B1005", request_id=request_id)
    await control.request_payment(customer_id="C1002", bill_id="B1005", request_id=request_id)
    outcome = await result(control, request_id)
    assert outcome["outcome"] == "created"
    assert len(await db.query("SELECT 1 FROM support.payment_requests")) == 1
    assert await moves(control, request_id) == ["awaiting_approval"]
