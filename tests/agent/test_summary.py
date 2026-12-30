"""This agent's summary: the fields it has and what the summarising model is told."""

import json

import pytest
from pydantic import ValidationError

from telco.agent import summary
from telco.context.compaction import Compaction

FULL = {
    "customer": {"identified": True, "customer_id": "C1001", "name": "Ada Park"},
    "issues": [{"what": "Mobile data was slow.", "status": "resolved", "outcome": "Data saver was on."}],
    "established_facts": [{"claim": "The line 555-0134 has 8.7 GB left.", "turn": 14}],
    "exact_identifiers": ["bill B-1042, $64.20"],
    "steps_tried": [{"step": "Restarted the phone.", "result": "No change."}],
    "payment_requests": [{"bill_id": "B-1042", "amount": "64.20", "status": "paid"}],
    "commitments": ["Told the customer the payment shows within a day."],
    "open_questions": ["Does the customer want a different plan?"],
    "current_state": "The bill is paid and the customer is asking about plans.",
    "next_action": "Read the plans.",
}


def test_a_full_summary_fits_and_comes_back_as_it_was_given():
    assert summary.SUMMARY.check(FULL) == FULL


def test_a_conversation_with_little_in_it_needs_only_the_customer_and_where_it_stands():
    least = summary.SUMMARY.check({"customer": {"identified": False}, "current_state": "The customer has only said hello."})
    assert least["customer"] == {"identified": False, "customer_id": None, "name": None}
    assert least["issues"] == [] and least["payment_requests"] == [] and least["next_action"] == ""


@pytest.mark.parametrize(
    "broken",
    [
        {**FULL, "current_state": None},
        {key: value for key, value in FULL.items() if key != "customer"},
        {**FULL, "issues": [{"what": "x", "status": "maybe"}]},
        {**FULL, "established_facts": [{"claim": "no turn"}]},
    ],
)
def test_an_answer_that_does_not_fit_is_refused(broken):
    with pytest.raises(ValidationError):
        summary.SUMMARY.check(broken)


def test_the_summary_is_saved_with_its_version_and_sent_as_json():
    assert summary.SUMMARY.version == summary.VERSION == 1
    message, _ = Compaction.view([], {"decision_id": "d", "through_turn_id": "t", "summary": summary.SUMMARY.check(FULL)})
    assert json.loads(message["parts"][0]["content"].split("\n\n", 1)[1]) == FULL


def test_every_field_tells_the_model_what_to_put_in_it():
    """The schema is the model's instructions for each field, so a list or a text with no description is a gap."""
    fields = summary.ConversationSummary.model_fields
    assert all(field.description for name, field in fields.items() if name != "customer"), fields


def test_the_instructions_cover_what_a_summary_must_not_do():
    said = summary.INSTRUCTIONS
    for needed in ("Record only what the conversation shows", "exactly as they appear", "removed to save space", "replaces that one"):
        assert needed in said, needed
