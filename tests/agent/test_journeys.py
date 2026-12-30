"""The three journeys of the assignment, end to end: HTTP in, workflows in a real worker, rows and events out.

The model is the scripted one, so these check the code around the model, not a model's judgement.
"""

import asyncio

from tests.payments.helpers import bill_status, provider_state, workflow_ended, workflow_row

from .helpers import MANUAL_URL, Chat, payment_requests, saved_messages, shown_text, tool_calls, types


async def test_account_question_is_answered_from_the_customers_own_data(api, knowledge):
    chat = await Chat.start(api)

    # Nothing about an account is read before the customer is identified.
    first = await chat.say("What plan am I on?")
    assert first["status"] == "completed" and "identify" in first["reply"]
    assert tool_calls(await chat.events(first["turn_id"])) == []
    assert (await chat.view())["customer_id"] is None

    second = await chat.say("My customer ID is C1001")
    found = await chat.events(second["turn_id"])
    assert tool_calls(found) == ["identify_customer", "get_lines"]
    assert types(found)[0] == "turn_start" and types(found)[-1] == "turn_end"
    assert "555-123-2001 is Active on the Basic Plan" in second["reply"] and "3 line(s)" in second["reply"]
    # What was streamed is what was saved.
    assert shown_text(found) == second["reply"]
    assert (await chat.view())["customer_id"] == "C1001"
    assert second["usage"]["model_calls"] == 3 and second["usage"]["tool_calls"] == 2

    # A later turn needs no identification: the conversation row remembers.
    third = await chat.say("And what bills do I have?")
    assert tool_calls(await chat.events(third["turn_id"])) == ["get_bills"]
    assert "B1001" in third["reply"] and "B1004" not in third["reply"]


async def test_troubleshooting_answer_links_to_the_manual_sections_it_used(api, knowledge):
    chat = await Chat.start(api)
    # The policy: technical support starts with identifying the customer. Nothing is searched before that.
    asked = await chat.say("My mobile data is not working")
    assert "identify" in asked["reply"] and tool_calls(await chat.events()) == []
    turn = await chat.say("My phone number is 555-123-2002")
    found = await chat.events(turn["turn_id"])

    assert tool_calls(found) == ["identify_customer", "search_manual"]
    # Inline links to a section of the source document; never a bare marker.
    assert turn["reply"].count(MANUAL_URL) == 2 and "[S" not in turn["reply"]
    assert shown_text(found) == turn["reply"]
    # The same references as data, each pointing at a section the search returned in this turn.
    returned = next(e["data"]["result"]["results"] for e in found if e["type"] == "tool_result" and e["data"]["tool"] == "search_manual")
    assert len(turn["references"]) == 2
    for reference in turn["references"]:
        assert reference["url"] in turn["reply"] and "#" in reference["url"]
        assert reference["chunk_id"] in [section["chunk_id"] for section in returned]
        assert reference["lines"][0] < reference["lines"][1] and reference["text"]
    # The model's own words keep the markers; the links are made by code.
    assert f"[{turn['references'][0]['ref']}]" in await saved_messages(turn["turn_id"])


async def test_overdue_bill_is_paid_after_the_customer_approves(api, knowledge, provider):
    chat = await Chat.start(api)
    turn = await chat.say("I'm C1002 and I want to pay my overdue bill")
    found = await chat.events()

    assert tool_calls(found) == ["identify_customer", "get_bills", "send_payment_request"]
    assert "payment request for bill B1005, for $425.00" in turn["reply"]
    # The request reaches the client as an event made by code, not as the model's words.
    request = next(e["data"]["request"] for e in found if e["type"] == "payment_request")
    assert (request["bill_id"], request["amount_cents"], request["status"]) == ("B1005", 42500, "awaiting_approval")
    # While the customer decides, nothing is running: the wait is rows.
    assert await bill_status() == "Awaiting Payment"
    assert (await workflow_ended(turn["turn_id"]))["status"] == "SUCCESS" and (await workflow_row(request["request_id"]))["status"] == "SUCCESS"
    assert (await chat.view())["open_payment_request"]["request_id"] == request["request_id"]
    assert (await provider_state(provider))["charges"] == []

    approved = await chat.decide(request, method="C1002-PM2")
    assert approved.status_code == 200
    # Code, not the model, says at once that the answer was seen. The agent is not woken while the payment is processed.
    seen = await chat.system_turn(written_by_code=True)
    assert seen["reply"] == "I can see you accepted the payment request for bill B1005. I'm processing the payment now."
    assert seen["usage"] is None and "assistant_message" in types(await chat.events())
    told = await chat.system_turn()
    assert told["status"] == "completed" and told["reply"] == "The payment of $425.00 went through. Bill B1005 is now paid."
    # The agent read the outcome from the database before saying so.
    assert tool_calls(await chat.events(told["turn_id"])) == ["get_payment_request"]
    assert await bill_status() == "Paid"
    assert len((await provider_state(provider))["charges"]) == 1
    assert (await chat.view())["open_payment_request"] is None
    assert [r["status"] for r in await payment_requests("C1002")] == ["paid"]


async def test_customer_returns_in_a_later_conversation_and_finishes_the_payment(api, knowledge, provider):
    first = await Chat.start(api)
    await first.say("I'm C1002 and I want to pay my overdue bill")
    request = (await first.view())["open_payment_request"]

    # They leave. Later, a new conversation: after identification the open request is found, not made again.
    later = await Chat.start(api)
    turn = await later.say("This is C1002, I'd like to pay my bill")
    assert "B1005 already has a payment request waiting" in turn["reply"]
    assert (await later.view())["open_payment_request"]["request_id"] == request["request_id"]
    assert len(await payment_requests("C1002")) == 1

    assert (await later.decide(request)).status_code == 200
    # The outcome is reported in the conversation the customer is in now.
    told = await later.system_turn()
    assert "Bill B1005 is now paid" in told["reply"] and await bill_status() == "Paid"
    assert [t["origin"] for t in (await first.view())["turns"]] == ["customer"]


async def test_declined_request_charges_nothing_and_the_bill_stays_overdue(api, knowledge, provider):
    chat = await Chat.start(api)
    await chat.say("I'm C1002 and I want to pay my overdue bill")
    request = (await chat.view())["open_payment_request"]

    assert (await chat.decide(request, decision="decline")).json()["status"] == "declined"
    told = await chat.system_turn(written_by_code=True)
    assert told["reply"] == "I can see you declined the payment request for bill B1005, so nothing was charged. What would you like to do instead?"
    assert await bill_status() == "Overdue" and (await provider_state(provider))["charges"] == []
    # No model call was spent on it, and the model's history holds what was said.
    assert [t["origin"] for t in (await chat.view())["turns"] if t["model"]] == ["customer"]
    assert "declined the payment request" in await saved_messages(told["turn_id"])
    # The customer can carry on: the bill is overdue again, so a new request can be sent.
    again = await chat.say("OK, I want to pay my overdue bill after all")
    assert "payment request for bill B1005" in again["reply"] and len(await payment_requests("C1002")) == 2


async def test_card_declined_by_the_provider_is_reported_as_not_paid(api, knowledge, provider):
    await provider.put("/admin/faults/charges.create", json={"decline": True})
    chat = await Chat.start(api)
    await chat.say("I'm C1002 and I want to pay my overdue bill")
    request = (await chat.view())["open_payment_request"]

    await chat.decide(request)
    told = await chat.system_turn()
    assert "declined by your payment provider" in told["reply"] and "is now paid" not in told["reply"]
    assert "Would you like me to send a new payment request?" in told["reply"]
    assert await bill_status() == "Overdue"


async def test_a_payment_a_person_resolves_later_is_reported_to_the_customer(api, knowledge, provider):
    # The provider cannot be reached at all, so the outcome is unknown and the request is parked.
    for endpoint in ("charges.create", "charges.lookup"):
        await provider.put(f"/admin/faults/{endpoint}", json={"error_rate": 1.0})
    chat = await Chat.start(api)
    await chat.say("I'm C1002 and I want to pay my overdue bill")
    request = (await chat.view())["open_payment_request"]
    await chat.decide(request)
    told = await chat.system_turn()
    assert "could not confirm whether the payment went through" in told["reply"] and await bill_status() == "Awaiting Payment"

    # A person checks with the provider and records that the charge did land.
    resolved = await api.post(f"/admin/payment-requests/{request['request_id']}/resolve", json={"outcome": "paid", "note": "seen in the provider's dashboard"})
    assert resolved.json()["status"] == "paid"
    for _ in range(200):
        replies = [t["reply"] for t in (await chat.view())["turns"] if t["origin"] == "system" and t["model"] and t["reply"]]
        if len(replies) == 2:
            break
        await asyncio.sleep(0.05)
    assert "Bill B1005 is now paid" in replies[-1] and await bill_status() == "Paid"
