"""The elision service, with no database and no model: it is plain code over data."""

import copy

from telco.context.elision import ELIDED, NEVER, NOT_WORTHWHILE, NOTHING_TO_REMOVE, Elision, Limits, Rule, call_again, characters, measured, tokens

LONG = {"rows": "x" * 1000}
RULES = {"read": Rule(version=2, marker=call_again), "search": Rule(version=1, marker=call_again), "identify": NEVER}


def service(**changes):
    values = {
        "limits": Limits(trigger_tokens=1000, min_freed_tokens=100), "characters_per_token": 2.0,
        "keep_recent_results": 1, "min_result_characters": 250,
    }  # fmt: skip
    return Elision(changes.pop("rules", RULES), **{**values, **changes})


def turn(turn_id, *results, size=None):
    """A saved turn: the customer's message, then a call and a result for each ``(tool, content)``, then an answer."""
    messages = [{"kind": "request", "parts": [{"part_kind": "user-prompt", "content": "hello"}]}]
    for at, (tool, content) in enumerate(results):
        call = f"call-{at}"
        messages.append({"kind": "response", "parts": [{"part_kind": "tool-call", "tool_name": tool, "tool_call_id": call}], "usage": {}})
        messages.append({"kind": "request", "parts": [{"part_kind": "tool-return", "tool_name": tool, "tool_call_id": call, "content": content}]})
    usage = {"input_tokens": size, "output_tokens": 10} if size else {}
    messages.append({"kind": "response", "parts": [{"part_kind": "text", "content": "done"}], "usage": usage})
    return {"turn_id": turn_id, "messages": messages}


def results(messages):
    return [part["content"] for message in messages for part in message["parts"] if part["part_kind"] == "tool-return"]


def test_the_size_is_the_last_answer_that_reports_its_tokens():
    assert tokens([]) == 0
    assert tokens([turn("t1", size=500)]) == 510
    # A later answer that reports nothing, as one cut short does, is passed over.
    assert tokens([turn("t1", size=500), turn("t2")]) == 510
    # The count is of what that turn was sent, so a caller can ask which turn it was.
    assert measured([turn("t1", size=500), turn("t2")]) == (510, "t1") and measured([turn("t1")]) == (0, None)


def test_no_round_under_the_trigger():
    assert service().plan([turn("t1", ("read", LONG), ("read", LONG))], [], 999) is None


def test_a_round_replaces_every_result_it_may_except_the_most_recent():
    turns = [turn("t1", ("read", LONG), ("search", LONG)), turn("t2", ("read", LONG))]
    before = copy.deepcopy(turns)
    decided = service().plan(turns, [], 1000)
    assert decided["outcome"] == ELIDED and decided["tokens_at_trigger"] == 1000
    assert [(replacement["target_turn_id"], replacement["target_tool_call_id"], replacement["tool"]) for replacement in decided["replacements"]] == [
        ("t1", "call-0", "read"), ("t1", "call-1", "search"),
    ]  # fmt: skip
    first = decided["replacements"][0]
    assert first["replaced_with"] == call_again("read", LONG) and first["rule_version"] == 2
    assert first["characters_before"] == characters(LONG) and first["characters_after"] == characters(first["replaced_with"])
    assert decided["tokens_freed"] == int(sum(replacement["characters_before"] - replacement["characters_after"] for replacement in decided["replacements"]) / 2.0)
    assert turns == before  # the saved conversation is not touched


def test_results_that_are_left_alone():
    small = {"rows": "x" * 100}
    turns = [turn("t1", ("identify", LONG), ("unlisted", LONG), ("search", LONG), ("read", small), ("read", LONG)), turn("t2", ("read", LONG))]
    # "identify" is never replaced, "unlisted" has no rule, "search" is switched off, and one result is small.
    decided = service(tools=frozenset({"read", "identify", "unlisted"})).plan(turns, [], 5000)
    assert [(replacement["tool"], replacement["target_tool_call_id"]) for replacement in decided["replacements"]] == [("read", "call-4")]


def test_a_marker_no_shorter_than_the_result_replaces_nothing():
    rules = {"read": Rule(version=1, marker=lambda tool, result: {"padding": "y" * 2000})}
    assert service(rules=rules).plan([turn("t1", ("read", LONG), ("read", LONG))], [], 5000)["outcome"] == NOTHING_TO_REMOVE


def test_a_round_that_would_free_too_little_replaces_nothing():
    turns = [turn("t1", ("read", LONG), ("read", LONG))]
    decided = service(limits=Limits(trigger_tokens=1000, min_freed_tokens=10_000)).plan(turns, [], 5000)
    assert decided == {"outcome": NOT_WORTHWHILE, "tokens_at_trigger": 5000, "tokens_freed": 0, "replacements": []}


def test_nothing_to_remove():
    assert service().plan([turn("t1", ("identify", LONG))], [], 5000)["outcome"] == NOTHING_TO_REMOVE
    # One result that may be removed, and it is the most recent, so it is kept.
    assert service().plan([turn("t1", ("read", LONG))], [], 5000)["outcome"] == NOTHING_TO_REMOVE


def test_keeping_no_recent_results_replaces_them_all():
    decided = service(keep_recent_results=0).plan([turn("t1", ("read", LONG), ("read", LONG))], [], 5000)
    assert len(decided["replacements"]) == 2


def test_a_second_round_leaves_the_first_decision_s_replacements_alone():
    turns = [turn("t1", ("read", LONG), ("read", LONG)), turn("t2", ("read", LONG))]
    first = service().plan(turns, [], 5000)["replacements"]
    turns.append(turn("t3", ("read", LONG), ("read", LONG)))
    second = service().plan(turns, first, 5000)["replacements"]
    assert [(replacement["target_turn_id"], replacement["target_tool_call_id"]) for replacement in second] == [("t2", "call-0"), ("t3", "call-0")]


def test_the_same_tool_call_id_in_two_turns_names_two_results():
    turns = [turn("t1", ("read", LONG)), turn("t2", ("read", LONG)), turn("t3", ("read", LONG))]
    replacements = service().plan(turns, [], 5000)["replacements"]
    assert [replacement["target_turn_id"] for replacement in replacements] == ["t1", "t2"]
    assert results(Elision.view(turns, replacements[:1])) == [replacements[0]["replaced_with"], LONG, LONG]


def test_the_view_with_no_edits_is_the_saved_messages():
    turns = [turn("t1", ("read", LONG)), turn("t2", ("search", LONG))]
    view = Elision.view(turns, [])
    assert view == [message for one in turns for message in one["messages"]]
    assert all(seen is saved for seen, saved in zip(view, [message for one in turns for message in one["messages"]]))


def test_the_view_sends_markers_and_changes_nothing_that_was_saved():
    turns = [turn("t1", ("read", LONG), ("search", LONG)), turn("t2", ("read", LONG))]
    before = copy.deepcopy(turns)
    replacements = service().plan(turns, [], 5000)["replacements"]
    view = Elision.view(turns, replacements)
    assert results(view) == [call_again("read", LONG), call_again("search", LONG), LONG]
    assert turns == before
    # Everything but the replaced content is as saved: the calls, the order, the other parts.
    assert [message["kind"] for message in view] == [message["kind"] for one in turns for message in one["messages"]]
    assert view[2]["parts"][0]["tool_call_id"] == "call-0" and view[2]["parts"][0]["tool_name"] == "read"
    # The same input gives the same output, which is what keeps a provider's cache valid from turn to turn.
    assert Elision.view(turns, replacements) == view


def test_the_settings_saved_beside_a_round():
    assert service(tools=frozenset({"read"})).settings() == {
        "trigger_tokens": 1000, "min_freed_tokens": 100, "characters_per_token": 2.0,
        "keep_recent_results": 1, "min_result_characters": 250, "tools": ["read"],
    }  # fmt: skip
