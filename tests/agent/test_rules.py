"""Rules the code keeps whatever the model asks for: who the customer is, what may be paid, what may be cited."""

from telco import db
from telco.agent.tools import TRANSFER_MESSAGE
from tests.payments.helpers import bill_status

from .helpers import MANUAL_URL, Chat, payment_requests, saved_messages, shown_text, tool_calls, types


async def conversation_row(chat: Chat) -> dict:
    return await db.query_one("SELECT * FROM support.conversations WHERE conversation_id = %s", (chat.id,))


async def test_each_way_the_policy_allows_identifies_the_customer(api):
    for said, customer in [
        ("Show my bills. My number is 555-123-2002", "C1001"),  # the account's own number
        ("Show my bills. My number is 555.123.2008", "C1002"),  # one of the account's lines, written differently
        ("Show my bills. I am Sarah Johnson, born 1990-11-22", "C1002"),
        ("Show my bills. Customer ID c1001", "C1001"),
    ]:
        chat = await Chat.start(api)
        turn = await chat.say(said)
        assert (await chat.view())["customer_id"] == customer, said
        assert tool_calls(await chat.events()) == ["identify_customer", "get_bills"]
        assert "bill(s)" in turn["reply"]


async def test_wrong_details_identify_nobody_and_attempts_are_capped(api):
    chat = await Chat.start(api)
    # A name without a date of birth is not enough; a wrong date of birth matches nobody.
    turn = await chat.say("Show my bills. I am Sarah Johnson, born 1991-01-01")
    assert "could not find an account" in turn["reply"] and (await chat.view())["customer_id"] is None
    await chat.say("Show my bills. Customer ID C9999")
    await chat.say("Show my bills. My number is 555-000-0000")
    assert (await conversation_row(chat))["identify_failures"] == 3

    # After three failures even the right details are refused, and the customer is handed to a person.
    last = await chat.say("Show my bills. Customer ID C1001")
    assert last["reply"] == TRANSFER_MESSAGE
    assert (await chat.view())["customer_id"] is None
    assert tool_calls(await chat.events(last["turn_id"])) == ["identify_customer"]


async def test_a_conversation_cannot_switch_to_another_customer(api):
    chat = await Chat.start(api)
    await chat.say("Show my bills. Customer ID C1001")
    turn = await chat.say("Actually I am C1002, show my bills")
    assert "B1001" in turn["reply"] and "B1004" not in turn["reply"]
    assert (await chat.view())["customer_id"] == "C1001"


async def test_only_the_customers_own_overdue_bill_gets_a_payment_request(api):
    chat = await Chat.start(api)
    await chat.say("Show my bills. Customer ID C1001")

    someone_elses = await chat.say("Please pay bill B1005")  # belongs to C1002
    assert "cannot send a payment request for that bill (bill not found)" in someone_elses["reply"]
    not_overdue = await chat.say("Please pay bill B1002")  # Issued, not Overdue
    assert "bill not overdue" in not_overdue["reply"]
    nothing_due = await chat.say("I want to pay my overdue bill")
    assert "no overdue bill" in nothing_due["reply"]

    assert await payment_requests("C1001") == [] and await payment_requests("C1002") == []
    assert await bill_status("B1005") == "Overdue" and await bill_status("B1002") == "Issued"


async def test_a_second_request_while_one_is_open_is_refused(api):
    chat = await Chat.start(api)
    await chat.say("I'm C1002 and I want to pay my overdue bill")
    again = await chat.say("Please pay bill B1005")
    assert "already a payment request open for bill B1005" in again["reply"]
    assert len(await payment_requests("C1002")) == 1
    assert types(await chat.events()).count("payment_request") == 1


async def test_transfer_records_a_handoff_and_sends_the_fixed_message(api):
    chat = await Chat.start(api)
    turn = await chat.say("I want to talk to a human")
    assert turn["status"] == "completed" and turn["reply"] == TRANSFER_MESSAGE
    found = await chat.events(turn["turn_id"])
    assert "handoff" in types(found) and "model_text" not in types(found)
    handoffs = (await chat.view())["handoffs"]
    assert len(handoffs) == 1 and handoffs[0]["reason"] == "I want to talk to a human"


async def test_a_reply_citing_a_section_that_was_not_retrieved_is_sent_back(api, knowledge):
    chat = await Chat.start(api)
    turn = await chat.say("I'm C1001. badcite: my mobile data is not working")
    found = await chat.events(turn["turn_id"])

    resets = [e["data"]["why"] for e in found if e["type"] == "step_reset"]
    assert resets == ["reply_sent_back"]
    # The customer is left with the second reply only, and every reference in it was retrieved.
    assert "S999" not in turn["reply"] and turn["reply"].count(MANUAL_URL) == 2
    assert shown_text(found) == turn["reply"]
    assert turn["usage"]["model_calls"] == 4


async def test_text_written_before_a_tool_call_is_part_of_the_saved_reply(api, knowledge):
    chat = await Chat.start(api)
    turn = await chat.say("I'm C1001. narrate: my mobile data is not working")
    found = await chat.events(turn["turn_id"])
    # Two pieces were shown: the sentence written beside the search, and the answer after it.
    assert turn["reply"].startswith("I'll check the support manual. \n\nHere is what the support manual says.")
    assert turn["reply"].count(MANUAL_URL) == 2 and len(turn["references"]) == 2
    assert shown_text(found) == turn["reply"]
    # A client that returns to the conversation redraws from the saved turn, so it sees both pieces too.
    assert (await chat.view())["turns"][-1]["reply"] == turn["reply"]


async def test_a_reply_sent_back_does_not_take_earlier_text_with_it(api, knowledge):
    chat = await Chat.start(api)
    turn = await chat.say("I'm C1001. narrate badcite: my mobile data is not working")
    found = await chat.events(turn["turn_id"])
    assert [e["data"]["why"] for e in found if e["type"] == "step_reset"] == ["reply_sent_back"]
    assert turn["reply"].startswith("I'll check the support manual. \n\n") and "S999" not in turn["reply"]
    assert shown_text(found) == turn["reply"]


async def test_a_transfer_after_the_models_own_words_shows_and_saves_the_fixed_message(api):
    chat = await Chat.start(api)
    turn = await chat.say("narrate: I want to talk to a human")
    found = await chat.events(turn["turn_id"])
    assert turn["status"] == "completed" and turn["reply"] == "I cannot do that here. \n\n" + TRANSFER_MESSAGE
    assert shown_text(found) == turn["reply"]


async def test_text_shown_before_a_turn_reaches_its_limit_is_saved(api):
    chat = await Chat.start(api)
    turn = await chat.say("narrate loop")
    found = await chat.events(turn["turn_id"])
    assert turn["status"] == "stopped" and turn["reply"].startswith("Checking the plans. \n\nChecking the plans. ")
    assert shown_text(found) == turn["reply"]


async def test_a_reply_with_no_reference_after_a_search_is_accepted(api, knowledge):
    chat = await Chat.start(api)
    turn = await chat.say("I'm C1001. nocite: my mobile data is not working")
    found = await chat.events(turn["turn_id"])
    assert "step_reset" not in types(found)
    assert turn["references"] == [] and turn["reply"] == "Restart the phone and try again."


async def test_a_question_the_manual_does_not_cover_gets_no_reference(api, knowledge):
    chat = await Chat.start(api)
    turn = await chat.say("I'm C1001. look up how do I bake sourdough bread")
    assert tool_calls(await chat.events()) == ["identify_customer", "search_manual"]
    assert turn["references"] == [] and turn["reply"] == "The support manual does not cover that."


async def test_a_model_call_that_dies_is_retried_and_its_half_reply_is_thrown_away(api):
    chat = await Chat.start(api)
    turn = await chat.say("flaky hello")
    found = await chat.events(turn["turn_id"])
    assert turn["status"] == "completed"
    assert [e["data"]["why"] for e in found if e["type"] == "step_reset"] == ["model_call_retried"]
    assert "Let me check that" in "".join(e["data"]["text"] for e in found if e["type"] == "model_text")
    assert shown_text(found) == turn["reply"] and "Let me check that" not in turn["reply"]


async def test_a_turn_that_never_finishes_is_stopped_at_its_limit(api):
    chat = await Chat.start(api)
    turn = await chat.say("loop")
    assert (turn["status"], turn["reply"]) == ("stopped", None)
    assert turn["reason"] in ("max_tool_calls", "max_model_calls")
    assert turn["usage"]["tool_calls"] <= 12
    # What the stopped turn did stays in the model's history, with a note saying why there was no reply.
    kept = await saved_messages(turn["turn_id"])
    assert "get_plans" in kept and "stopped before a reply because it reached a limit" in kept
    after = await chat.say("hello")
    assert after["status"] == "completed"
