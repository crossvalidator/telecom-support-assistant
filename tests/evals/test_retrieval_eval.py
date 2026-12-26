"""The retrieval eval: its questions name real sections, and a run records and reports what the search returned.

How many questions the search answers is a measure, read by a person; no test
fixes it at a number.
"""

import json
from collections import Counter

from telco import db
from telco.config import SCRIPTED_MODEL
from telco.evals import retrieval as evals
from telco.evals import run as runs
from telco.evals.questions import NOT_COVERED, QUESTIONS, Question


async def test_every_question_names_sections_the_manual_has(knowledge):
    sections = {row["anchor"] for row in await db.query("SELECT anchor FROM support.doc_chunks")}
    named = {section for question in QUESTIONS for section in question.accepted}
    assert named <= sections, named - sections
    # Every section was written from at least three times, and no question is asked twice.
    written_from = Counter(question.source for question in QUESTIONS)
    assert set(written_from) == sections and min(written_from.values()) >= 3
    texts = [question.text for question in QUESTIONS] + list(NOT_COVERED)
    assert len(texts) == len(set(texts))


async def test_a_question_records_where_its_answer_was_returned(knowledge):
    question = Question("my SIM card is locked and asks for a PUK", "sim-card-issues", ("diagnostic-actions-read-only",))
    record = await evals.ask("test", question.text, question)
    assert record["covered"] and record["place"] == 1 and record["source_place"] == 1
    assert record["reranked"] is True and record["returned"][0]["rerank_score"] is not None
    assert record["returned"][0]["section"] == "sim-card-issues" and len(record["returned"]) == record["top_k"]

    # A section that answers the question counts even when the one it was written from is not returned.
    other = Question(question.text, "what-is-mms", ("sim-card-issues",))
    record = await evals.ask("test", other.text, other)
    assert record["place"] == 1 and record["source_place"] is None

    record = await evals.ask("test", "how do I bake sourdough bread", None)
    assert not record["covered"] and record["returned"] == [] and record["place"] is None
    assert record["reranked"] is False and record["seconds"] >= 0
    json.dumps(record)  # plain data


async def test_a_run_writes_one_line_per_question_and_reports_the_misses(knowledge, tmp_path, monkeypatch):
    monkeypatch.setattr(runs, "EVAL_DIR", tmp_path)
    records = await evals.run("r1")
    assert len(records) == len(QUESTIONS) + len(NOT_COVERED)
    assert evals.read("r1") == records

    text = evals.report(records)
    assert f"Questions the manual answers: {len(QUESTIONS)}" in text
    assert f"Questions the manual does not cover: {len(NOT_COVERED)}" in text
    assert "Search time: typical " in text and "The reranker was not used" not in text
    for row in records:
        missed = row["covered"] and not row["place"]
        assert (f'"{row["question"]}"' in text) == (missed or (not row["covered"] and bool(row["returned"])))


async def test_a_question_sent_to_the_assistant_records_the_searches_it_made(api, knowledge):
    question = Question("my SIM card is locked and asks for a PUK", "sim-card-issues")
    row = await evals.ask_assistant(api, "test", question.text, question)
    assert row["problem"] is None and row["through"] == "assistant" and row["model"] == SCRIPTED_MODEL
    # The scripted model identifies the customer from the ID in front, then searches with the customer's words.
    assert [search["query"] for search in row["searches"]] == [evals.WHO + question.text]
    assert row["place"] == 1 and row["returned"][0]["section"] == "sim-card-issues"
    assert row["usage"]["model_calls"] >= 1 and row["reply"] and row["conversation_id"]
    # Everything that happened is kept for the judge, without the pieces of the reply as it was typed.
    kinds = [event["type"] for event in row["events"]]
    assert "tool_call" in kinds and "turn_end" in kinds and "model_text" not in kinds
    json.dumps(row)

    # A message it does not search for: no searches, so nothing found.
    row = await evals.ask_assistant(api, "test", "what are my bills", Question("what are my bills", "sim-card-issues"))
    assert row["problem"] is None and row["searches"] == [] and row["place"] is None


async def test_a_run_through_the_assistant_continues_where_it_stopped(stack, seeded, knowledge, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(runs, "EVAL_DIR", tmp_path)
    first = await evals.run_assistant("r1", limit=3, api_url=stack["api_url"])
    assert len(first) == 3 and len({row["question"] for row in first}) == 3
    capsys.readouterr()
    again = await evals.run_assistant("r1", limit=3, api_url=stack["api_url"])
    assert again == first and "3 already asked" in capsys.readouterr().out
    text = evals.report(first)
    assert "asked through the assistant (fake-agent)" in text and "the assistant searched:" in text and "Usage: " in text


def test_the_best_of_several_searches_counts():
    hit = lambda section: {"section": section, "ref": "S1", "full_text_rank": 1, "dense_similarity": 0.7}  # noqa: E731
    searches = [{"query": "one", "returned": [hit("x"), hit("y")]}, {"query": "two", "returned": [hit("x"), hit("b"), hit("a")]}]
    row = evals.record("r", "q", Question("q", "a", ("b",)), searches, through="assistant")
    assert (row["place"], row["source_place"]) == (2, 3) and [h["section"] for h in row["returned"]] == ["x", "b", "a"]
    text = evals.report([{**row, "model": "m", "dense": True}, {**evals.record("r", "q2", Question("q2", "a"), searches[:1], through="assistant"), "dense": True}])
    assert '"q2"\n    answered by: a\n    searched "one": x, y' in text


def test_the_report_counts_places():
    def row(question, place, source_place, returned, covered=True):
        hits = [{"section": name, "ref": "S1", "full_text_rank": 1, "dense_similarity": 0.7} for name in returned]
        return {
            "run": "r1", "commit": "abc", "top_k": 4, "dense": True, "question": question, "covered": covered, "through": "search",
            "accepted": ["a", "b"], "place": place, "source_place": source_place, "returned": hits, "searches": [{"query": question, "returned": hits}],
        }  # fmt: skip

    text = evals.report(
        [
            row("first", 1, 1, ["a"]),
            row("second by another section", 2, None, ["x", "b"]),
            row("missed", None, None, ["x", "y"]),
            row("off topic and quiet", None, None, [], covered=False),
            row("off topic and answered", None, None, ["x"], covered=False),
        ]
    )
    assert "a section that answers it was returned:   2 of 3" in text
    assert "... and was the first one returned:       1 of 3" in text
    assert "the section it was written from returned: 1 of 3" in text
    assert "average of 1/place (1.0 is always first):  0.50" in text
    assert '"missed"\n    answered by: a, b\n    returned:    x, y' in text
    assert "returned nothing: 1 of 2" in text
    assert '"off topic and answered"\n    first returned: x (shares a word; similarity 0.7)' in text
    assert '"first"' not in text and '"off topic and quiet"' not in text


def test_the_questions_that_changed_since_an_earlier_run_are_listed():
    def row(run, question, place, returned=("x",), covered=True):
        hits = [{"section": name} for name in returned]
        return {"run": run, "question": question, "covered": covered, "place": place, "returned": hits, "searches": [{"query": question, "returned": hits}]}

    earlier = [row("old", "gained", None), row("old", "lost", 2), row("old", "up", 3), row("old", "down", 1), row("old", "same", 1),
               row("old", "now answered", None, (), False)]  # fmt: skip
    now = [row("new", "gained", 1), row("new", "lost", None), row("new", "up", 1), row("new", "down", 4), row("new", "same", 1),
           row("new", "now answered", None, ("x",), False), row("new", "asked only now", 1)]  # fmt: skip
    text = evals.changes(now, earlier)
    assert "Against run old, question by question (6 asked in both):" in text
    assert "found in both: 3, of which 1 moved up and 1 moved down" in text
    assert 'Found now, not before: 1\n    "gained" (not found, now place 1)' in text
    assert 'Found before, not now: 1\n    "lost" (place 2, now not found)' in text
    assert 'Off-topic, given nothing before and sections now: 1\n    "now answered"' in text
    assert "asked only now" not in text and "given sections before" not in text
