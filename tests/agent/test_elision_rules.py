"""This agent's table of elision rules."""

from telco.agent import elision_rules
from telco.agent.tools import tools, transfer_to_human_agents
from telco.context.elision import Elision, Limits, characters

SEARCH = {
    "outcome": "found",
    "results": [
        {
            "ref": "S12", "chunk_id": "manual#data-saver-mode", "document": "Manual", "heading_path": ["Mobile Data", "Data Saver Mode"],
            "url": "https://example.test/manual.md#data-saver-mode", "lines": [10, 20], "text": "Turn it off. " * 60,
        }
    ],
    "message": "Cite each section you use.",
}  # fmt: skip


def test_every_tool_the_agent_has_is_in_the_table():
    """A new tool must be given a rule, or ``NEVER``, before it ships."""
    assert set(elision_rules.RULES) == {*tools.tools, transfer_to_human_agents.__name__}


def test_tools_about_identity_and_money_are_never_replaced():
    for tool in ("identify_customer", "get_payment_request", "send_payment_request", "transfer_to_human_agents"):
        assert elision_rules.RULES[tool] is None, tool


def test_a_search_keeps_its_markers_and_headings_and_loses_its_text():
    marker = elision_rules.RULES["search_manual"].marker("search_manual", SEARCH)
    assert marker["sections"] == [{"ref": "S12", "heading": "Mobile Data > Data Saver Mode"}]
    assert "results" not in marker and "search_manual again" in marker["message"]
    assert characters(marker) < characters(SEARCH) / 3


def test_a_search_that_found_nothing_is_left_as_it_is():
    nothing = {"outcome": "nothing_found", "results": []}
    assert elision_rules.RULES["search_manual"].marker("search_manual", nothing) == nothing
    # The service replaces a result only with something shorter, so this one stays, however the limits are set.
    service = Elision(
        elision_rules.RULES, limits=Limits(trigger_tokens=1, min_freed_tokens=0), characters_per_token=2.1,
        keep_recent_results=0, min_result_characters=0,
    )  # fmt: skip
    result = {"part_kind": "tool-return", "tool_name": "search_manual", "tool_call_id": "c1", "content": nothing}
    decided = service.plan([{"turn_id": "t1", "messages": [{"kind": "request", "parts": [result]}]}], [], 10)
    assert decided["outcome"] == "nothing_to_remove"


def test_an_account_read_says_it_may_be_out_of_date():
    marker = elision_rules.RULES["get_lines"].marker("get_lines", {"lines": []})
    assert marker["elided"] is True and "out of date" in marker["message"] and "get_lines again" in marker["message"]
