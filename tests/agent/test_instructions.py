"""The agent's instructions are the provider's policy, except where docs/policy-edits.md says otherwise."""

from pathlib import Path

from telco.agent import instructions, tools
from telco.config import settings

# The policy lines that were replaced or removed. Every other line must be in the instructions word for word.
EDITED = {3, 110, 111, 117, 125, 126, 128, 133, 135, 136, 137, 138, 142, 143, 144, 145, 146, 147, 148, 149, 155}


def test_every_policy_line_is_kept_word_for_word_except_the_declared_edits():
    policy = (Path(settings.data_dir) / "main_policy.md").read_text().splitlines()
    ours = instructions.source().split("## In this system")[0].splitlines()
    kept = {line.strip() for line in ours}
    missing = {number for number, line in enumerate(policy, start=1) if line.strip() and line.strip() not in kept}
    assert missing == EDITED
    # The sections are in the policy's order.
    headings = [line for line in policy if line.startswith("#")]
    assert [line for line in ours if line.startswith("#")] == headings


def test_the_instructions_name_only_tools_that_exist():
    text = instructions.source()
    names = set(tools.tools.tools) | {"transfer_to_human_agents"}
    for name in names:
        assert name in text or name in ("get_customer", "get_lines", "get_bills", "get_plans"), name
    for gone in ("make_payment", "check_payment_request"):
        assert gone not in text


def test_time_and_identity_are_filled_in():
    text = instructions.render()
    assert "The current time is 2025-02-25 12:08:00 UTC-05:00." in text and "The user has not been identified yet." in text
    assert "{" not in text
    known = instructions.render({"customer_id": "C1002", "full_name": "Sarah Johnson"})
    assert "The user has been identified as Sarah Johnson, customer ID C1002." in known
