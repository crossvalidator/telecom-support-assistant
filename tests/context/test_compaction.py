"""The compaction service, with no database and no model: it is plain code over data."""

import copy
import json

import pytest
from pydantic import BaseModel, ValidationError
from pydantic_ai.messages import ModelMessagesTypeAdapter

from telco.context.compaction import PREFACE, Compaction, Limits, Summary
from telco.context.elision import call_again


class Notes(BaseModel):
    state: str
    facts: list[str] = []


def service(**changes):
    values = {"limits": Limits(trigger_tokens=1000, handoff_tokens=5000), "keep_recent_turns": 2, "characters_per_token": 2.0}
    return Compaction(**{**values, **changes})


def turn(turn_id, said="hello", *results):
    """A saved turn: the customer's message, then a call and a result for each ``(tool, content)``, then an answer."""
    messages = [{"kind": "request", "parts": [{"part_kind": "user-prompt", "content": said}]}]
    for at, (tool, content) in enumerate(results):
        call = f"call-{at}"
        messages.append({"kind": "response", "parts": [{"part_kind": "tool-call", "tool_name": tool, "tool_call_id": call, "args": {"line": "555-0134"}}]})
        messages.append({"kind": "request", "parts": [{"part_kind": "tool-return", "tool_name": tool, "tool_call_id": call, "content": content}]})
    messages.append({"kind": "response", "parts": [{"part_kind": "thinking", "content": "hm"}, {"part_kind": "text", "content": f"answer to {said}"}]})
    return {"turn_id": turn_id, "messages": messages}


def conversation(count):
    return [turn(f"t{number}", f"question {number}") for number in range(1, count + 1)]


def compaction(through, **summary):
    return {"decision_id": f"d-{through}", "through_turn_id": through, "summary": {"state": "so far", **summary}}


# ---------------------------------------------------------------- what to summarise


def test_nothing_is_planned_under_the_limit():
    assert service().plan(conversation(8), None, 999) is None


def test_the_summary_is_to_cover_every_turn_before_the_recent_ones():
    turns = conversation(8)
    before = copy.deepcopy(turns)
    assert service().plan(turns, None, 1000) == {"through_turn_id": "t6", "tokens_at_trigger": 1000}
    assert service(keep_recent_turns=0).plan(turns, None, 1200)["through_turn_id"] == "t8"
    assert turns == before  # the saved conversation is not touched


def test_nothing_is_planned_while_there_are_no_turns_before_the_recent_ones():
    assert service().plan(conversation(2), None, 4000) is None
    assert service().plan(conversation(1), None, 4000) is None
    assert service().plan(conversation(3), None, 4000)["through_turn_id"] == "t1"


def test_nothing_is_planned_when_the_summary_in_use_already_covers_those_turns():
    turns = conversation(8)
    # The conversation is still over the limit with a summary in use: its recent turns alone are that large.
    assert service().plan(turns, compaction("t6"), 4000) is None
    assert service().plan(turns, compaction("t7"), 4000) is None
    assert service().plan(turns, compaction("t5"), 4000)["through_turn_id"] == "t6"


def test_past_the_hard_limit():
    assert not service().too_long(4999)
    assert service().too_long(5000)


def test_the_limits_of_a_model_or_the_default():
    by_model = {"default": {"trigger_tokens": 300000, "handoff_tokens": 900000}, "small": {"trigger_tokens": 50000, "handoff_tokens": 120000}}
    assert Limits.for_model(by_model, "small") == Limits(trigger_tokens=50000, handoff_tokens=120000)
    assert Limits.for_model(by_model, "unlisted") == Limits(trigger_tokens=300000, handoff_tokens=900000)


def test_the_settings_saved_with_a_compaction():
    assert service().settings() == {"trigger_tokens": 1000, "handoff_tokens": 5000, "keep_recent_turns": 2}


# ---------------------------------------------------------------- what the model is sent


def test_with_no_summary_every_turn_is_sent():
    turns = conversation(4)
    assert Compaction.view(turns, None) == (None, turns)


def test_with_a_summary_the_model_is_sent_it_and_the_turns_after():
    turns = conversation(5)
    before = copy.deepcopy(turns)
    message, kept = Compaction.view(turns, compaction("t3", facts=["bill B-1042 is $64.20"]))
    assert [each["turn_id"] for each in kept] == ["t4", "t5"]
    said = message["parts"][0]["content"]
    assert said.startswith(PREFACE)
    assert json.loads(said.removeprefix(PREFACE)) == {"state": "so far", "facts": ["bill B-1042 is $64.20"]}
    assert turns == before
    # The model library reads it as a message of its own, followed by the turns that are kept.
    read = ModelMessagesTypeAdapter.validate_python([message, *[each for one in kept for each in one["messages"]]])
    assert read[0].parts[0].content == said and len(read) == 1 + 2 * 2


def test_a_summary_of_the_whole_conversation_leaves_no_turn():
    assert Compaction.view(conversation(3), compaction("t3"))[1] == []


# ---------------------------------------------------------------- what the summarising model reads


def test_the_transcript_is_the_turns_to_summarise_numbered_as_in_the_whole_conversation():
    turns = [turn("t1", "my data is slow", ("get_lines", {"lines": 2})), turn("t2", "and my bill?"), turn("t3", "thanks")]
    assert Compaction.transcript(turns, [], None, "t2") == (
        "Turn 1\n"
        "User: my data is slow\n"
        'Assistant called get_lines with {"line": "555-0134"}\n'
        'Result of get_lines: {"lines": 2}\n'
        "Assistant: answer to my data is slow\n"
        "\n"
        "Turn 2\n"
        "User: and my bill?\n"
        "Assistant: answer to and my bill?\n"
    )


def test_the_transcript_shows_a_replaced_result_as_its_marker():
    long = {"rows": "x" * 400}
    turns = [turn("t1", "one", ("get_lines", long)), turn("t2", "two", ("get_lines", long))]
    marker = call_again("get_lines", long)
    replaced = [{"target_turn_id": "t1", "target_tool_call_id": "call-0", "replaced_with": marker}]
    text = Compaction.transcript(turns, replaced, None, "t2")
    assert f"Result of get_lines: {json.dumps(marker)}" in text
    assert text.count("x" * 400) == 1  # the second turn's result is whole


def test_a_second_summary_starts_from_the_first_and_reads_only_the_turns_since():
    text = Compaction.transcript(conversation(6), [], compaction("t2", facts=["identified"]), "t4")
    assert text.startswith('Summary of turns 1 to 2:\n{"state": "so far", "facts": ["identified"]}\n\nTurn 3\n')
    assert "question 4" in text
    assert "question 2" not in text and "question 5" not in text


def test_a_tool_error_and_a_reply_sent_back_are_in_the_transcript():
    turns = [turn("t1")]
    turns[0]["messages"].insert(1, {"kind": "request", "parts": [
        {"part_kind": "retry-prompt", "tool_name": "get_bills", "tool_call_id": "c", "content": "no such bill"},
        {"part_kind": "retry-prompt", "tool_name": None, "content": "cite a section"},
    ]})  # fmt: skip
    text = Compaction.transcript(turns, [], None, "t1")
    assert "get_bills failed: no such bill\n" in text and "The reply was not accepted: cite a section\n" in text
    assert "hm" not in text  # the model's own reasoning is left out


def test_a_transcript_up_to_a_turn_that_is_not_there_is_refused():
    with pytest.raises(ValueError, match="t9"):
        Compaction.transcript(conversation(3), [], None, "t9")


# ---------------------------------------------------------------- a size without a provider's count


def test_the_estimate_counts_what_was_said_the_calls_and_the_results():
    messages = turn("t1", "x" * 100, ("get_lines", {"rows": "y" * 80}))["messages"]
    said, call, result, answer = 100, len('{"line": "555-0134"}'), len(json.dumps({"rows": "y" * 80})), len("hm") + len("answer to " + "x" * 100)
    assert service().estimate(messages) == int((said + call + result + answer) / 2.0)
    assert service().estimate([]) == 0


# ---------------------------------------------------------------- an agent's schema


def test_an_answer_is_checked_against_the_schema():
    summary = Summary(version=3, schema=Notes, instructions="Summarise.")
    assert summary.check({"state": "waiting"}) == {"state": "waiting", "facts": []}
    assert summary.check(Notes(state="done", facts=["paid"])) == {"state": "done", "facts": ["paid"]}
    with pytest.raises(ValidationError):
        summary.check({"facts": ["no state"]})
