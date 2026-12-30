"""The part of ``begin_turn`` that shortens a conversation, run here without a worker."""

from telco import conversations
from telco.agent import turn as agent_turn
from telco.context import replacements
from telco.context.elision import Elision, Limits
from telco.ids import new_id

RULES = agent_turn.RULES


def low() -> Elision:
    return Elision(RULES, limits=Limits(trigger_tokens=100, min_freed_tokens=10), characters_per_token=2.1, keep_recent_results=0, min_result_characters=250)


async def long_conversation() -> tuple[str, str, list[dict]]:
    """A conversation of one saved turn with a long result, and a second turn about to begin."""
    conversation_id = new_id()
    await conversations.create(conversation_id)
    ids = []
    for at in range(2):
        created, _ = await conversations.create_turn(
            turn_id=new_id(), conversation_id=conversation_id, origin="customer", idempotency_key=f"key-{at}", text="hello"
        )
        ids.append(str(created["turn_id"]))
    result = {"part_kind": "tool-return", "tool_name": "get_lines", "tool_call_id": "call-0", "content": {"lines": "x" * 3000}}
    answer = {"kind": "response", "parts": [{"part_kind": "text", "content": "done"}], "usage": {"input_tokens": 5000, "output_tokens": 10}}
    history = [{"turn_id": ids[0], "messages": [{"kind": "request", "parts": [result]}, answer]}]
    return conversation_id, ids[1], history


async def test_over_the_limit_a_decision_is_saved_and_its_replacements_returned(seeded, monkeypatch):
    monkeypatch.setattr(agent_turn, "elision", low())
    conversation_id, turn_id, history = await long_conversation()
    replaced = await agent_turn.shorten(conversation_id, turn_id, history)
    assert [(row["tool"], row["target_tool_call_id"], row["decision_turn_id"]) for row in replaced] == [("get_lines", "call-0", turn_id)]
    assert [row["outcome"] for row in await replacements.decisions(conversation_id)] == ["elided"]


async def test_under_the_limit_nothing_is_written(seeded):
    # The settings' own limits: 90,000 tokens.
    conversation_id, turn_id, history = await long_conversation()
    assert await agent_turn.shorten(conversation_id, turn_id, history) == []
    assert await replacements.decisions(conversation_id) == []


async def test_the_step_run_twice_returns_what_the_first_run_saved(seeded, monkeypatch):
    monkeypatch.setattr(agent_turn, "elision", low())
    conversation_id, turn_id, history = await long_conversation()
    first = await agent_turn.shorten(conversation_id, turn_id, history)
    second = await agent_turn.shorten(conversation_id, turn_id, history)
    assert second == first and len(first) == 1
    assert len(await replacements.decisions(conversation_id)) == 1


async def test_a_failure_while_deciding_does_not_stop_the_turn(seeded, monkeypatch, caplog):
    class Broken:
        def plan(self, *args):
            raise RuntimeError("a rule raised")

    monkeypatch.setattr(agent_turn, "elision", Broken())
    conversation_id, turn_id, history = await long_conversation()
    assert await agent_turn.shorten(conversation_id, turn_id, history) == []
    assert await replacements.decisions(conversation_id) == []
    assert "shortening the conversation failed" in caplog.text


async def test_a_failure_while_saving_keeps_the_replacements_already_on_record(seeded, monkeypatch):
    monkeypatch.setattr(agent_turn, "elision", low())
    conversation_id, turn_id, history = await long_conversation()
    earlier = await agent_turn.shorten(conversation_id, turn_id, history)

    async def fails(**_):
        raise ConnectionError("the database went away")

    monkeypatch.setattr(replacements, "record", fails)
    third, _ = await conversations.create_turn(turn_id=new_id(), conversation_id=conversation_id, origin="customer", idempotency_key="key-3", text="hi")
    more = history + [{"turn_id": turn_id, "messages": [{**history[0]["messages"][0], "parts": [{**history[0]["messages"][0]["parts"][0], "tool_call_id": "call-9"}]}, history[0]["messages"][1]]}]
    assert await agent_turn.shorten(conversation_id, str(third["turn_id"]), more) == earlier


def test_a_turn_begun_on_an_earlier_version_is_read_as_it_was_meant():
    # The first shape: the messages in one list. One turn, nothing replaced, no summary.
    old = {"outcome": "started", "history": [{"kind": "request", "parts": []}, {"kind": "response", "parts": []}]}
    assert agent_turn._loaded(old) == ([{"turn_id": "", "messages": old["history"]}], [], None)
    # The shape before summaries: turns and replacements, and no summary.
    before = {"outcome": "started", "history": [{"turn_id": "t1", "messages": []}], "replacements": [{"tool": "get_lines"}]}
    assert agent_turn._loaded(before) == (before["history"], before["replacements"], None)
    new = {**before, "compaction": {"decision_id": "d1", "through_turn_id": "t1", "summary": {}}}
    assert agent_turn._loaded(new) == (new["history"], new["replacements"], new["compaction"])
    assert agent_turn._loaded({"outcome": "started", "history": []}) == ([], [], None)


def test_the_limits_are_looked_up_by_model_name():
    by_model = {"default": {"trigger_tokens": 90000, "min_freed_tokens": 20000}, "openai:gpt-6-luna": {"trigger_tokens": 250000, "min_freed_tokens": 20000}}
    assert Limits.for_model(by_model, "openai:gpt-6-luna").trigger_tokens == 250000
    assert Limits.for_model(by_model, "anthropic:claude-haiku-5-5") == Limits(trigger_tokens=90000, min_freed_tokens=20000)
    # The settings as shipped: one default for every model.
    assert agent_turn.elision.settings() == {
        "trigger_tokens": 90000, "min_freed_tokens": 20000, "characters_per_token": 2.1,
        "keep_recent_results": 3, "min_result_characters": 250, "tools": None,
    }  # fmt: skip


async def test_a_summary_that_cannot_be_read_is_tried_again_and_then_the_turn_begins_without_one(monkeypatch, caplog):
    import pytest

    from telco.context import summaries

    async def fails(conversation_id):
        raise ConnectionError("the database went away")

    monkeypatch.setattr(summaries, "newest", fails)
    # Not the last attempt: the error is raised, so the step is tried again.
    with pytest.raises(ConnectionError):
        await agent_turn.newest_summary("c1", last_attempt=False)
    # The last attempt: the turn is not failed for the sake of a summary.
    assert await agent_turn.newest_summary("c1", last_attempt=True) is None
    assert "reading the summary failed" in caplog.text
