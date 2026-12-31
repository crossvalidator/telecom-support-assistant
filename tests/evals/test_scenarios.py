"""The eval, on the scripted model: every scenario passes its checks, and a scenario that goes wrong is reported as such."""

import asyncio
import json
import os
import sys

import pytest

from telco.config import SCRIPTED_MODEL
from telco.evals import checks as c
from telco.evals import run as evals
from telco.scenarios import SCENARIOS, Scenario


@pytest.mark.parametrize("name", list(SCENARIOS))
async def test_the_scripted_model_passes_every_scenario(api, knowledge, name):
    record = await evals.play_once(api, "test", name, SCENARIOS[name], 1)
    assert record["outcome"] == "passed", (record["problem"], [check for check in record["checks"] if not check["passed"]])
    # The record holds what a later reading needs: the rules to judge, the usage, the turns' times and the events.
    assert record["rules"] == list(SCENARIOS[name].rules) and record["model"] == SCRIPTED_MODEL
    assert record["usage"]["model_calls"] >= 1 and record["turn_seconds"] and record["events"]
    json.dumps(record)  # plain data


async def test_a_reply_that_cites_nothing_fails_its_check(api, knowledge):
    # The scripted model answers a message that says "nocite" from the manual without a reference.
    scenario = Scenario(
        "Troubleshooting with no reference",
        (("say", "nocite: my mobile data is not working"), ("say", "My phone number is 555-123-2002")),
        (c.every_turn_completed(), c.called("search_manual"), c.cited_the_manual()),
        ("steps_from_manual",),
    )
    record = await evals.play_once(api, "test", "nocite", scenario, 1)
    assert record["outcome"] == "failed" and record["problem"] is None
    assert [(check["name"], check["found"]) for check in record["checks"] if not check["passed"]] == [("cited the manual", "no reply gave a reference")]


async def test_a_run_meant_to_be_shortened_fails_on_a_worker_with_the_usual_limits(api):
    record = await evals.play_once(api, "test", "account", SCENARIOS["account"], 1, shortened=True)
    assert record["outcome"] == "failed" and record["shortened"] is True
    assert [(check["name"], check["found"]) for check in record["checks"] if not check["passed"]] == [
        ("old tool results were replaced", "no tool result was replaced: the conversation never reached the size limit")
    ]
    # Nothing was sent shortened, so the report does not mention it.
    assert evals.shortening([record]) == {"decisions": {}, "tools": {}} and "Sent to the model shortened" not in evals.report([record])


async def test_a_run_meant_to_be_sent_summaries_fails_on_a_worker_with_the_usual_limits(api, control):
    record = await evals.play_once(api, "test", "account", SCENARIOS["account"], 1, compacted=control)
    assert record["outcome"] == "failed" and record["compacted"] is True
    assert [(check["name"], check["found"]) for check in record["checks"] if not check["passed"]] == [
        ("a later turn was sent a summary", "no turn was sent a summary: none was asked for, so the conversation never reached the limit")
    ]
    assert "Summaries of older turns" not in evals.report([record])


def test_what_was_sent_shortened_is_counted_from_the_record():
    turns = [{"turn_id": f"t{n}"} for n in range(1, 6)]
    decisions = [
        {"number": 1, "turn_id": "t3", "outcome": "elided", "replacements": [{"tool": "get_lines"}, {"tool": "search_manual"}]},
        {"number": 2, "turn_id": "t4", "outcome": "not_worthwhile", "replacements": []},
        {"number": 3, "turn_id": "t5", "outcome": "elided", "replacements": [{"tool": "get_bills"}]},
    ]

    def call(turn_id, tool):
        return {"type": "tool_call", "data": {"turn_id": turn_id, "tool": tool}}

    events = [call("t1", "get_lines"), call("t2", "search_manual"), call("t2", "get_bills"), call("t4", "get_lines"), {"type": "turn_end", "data": {}}]
    record = {"conversations": [{"turns": turns, "context_decisions": decisions}], "events": events}
    assert evals.shortening([record, record]) == {
        "decisions": {"elided": 4, "not_worthwhile": 2},
        # The lines were read again after they were replaced; the bills and the search were not.
        "tools": {"get_lines": {"replaced": 2, "called_again": 2}, "search_manual": {"replaced": 2, "called_again": 0}, "get_bills": {"replaced": 2, "called_again": 0}},
    }  # fmt: skip
    # A record made before conversations listed their decisions is read as having none.
    assert evals.shortening([{"conversations": [{"turns": turns}], "events": events}]) == {"decisions": {}, "tools": {}}


async def test_an_expected_payment_request_that_was_never_made_fails(api):
    # The customer has no overdue bill, so no request is made and there is nothing to approve.
    scenario = Scenario(
        "Approve a request that does not exist",
        (("say", "I'm C1001 and I want to pay my bill"), ("decide", "approve")),
        (c.one_payment_request("B1002", "paid", "Paid"),),
        (),
    )
    record = await evals.play_once(api, "test", "no-request", scenario, 1)
    assert (record["outcome"], record["problem"]) == ("failed", "no payment request was waiting to be answered")
    assert record["checks"][0]["found"] == "0 payment requests were made"


async def test_a_system_that_does_not_answer_in_time_is_not_counted_against_the_model(api, monkeypatch):
    monkeypatch.setattr(evals, "STEP_SECONDS", 0.001)
    record = await evals.play_once(api, "test", "account", SCENARIOS["account"], 1)
    assert record["outcome"] == "not_completed"
    assert record["problem"] == "the end of the turn did not come within 0.001 seconds"


async def test_a_run_writes_one_line_per_scenario_and_continues_where_it_stopped(stack, seeded, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(evals, "EVAL_DIR", tmp_path)
    # "payment" changes the bill, and is played twice: only a reset between the two lets the second find it overdue.
    records = await evals.run("one", ["account", "payment"], repeats=2, api_url=stack["api_url"])
    assert sorted((r["scenario"], r["repeat"], r["outcome"]) for r in records) == [
        ("account", 1, "passed"), ("account", 2, "passed"), ("payment", 1, "passed"), ("payment", 2, "passed"),
    ]  # fmt: skip
    assert len(evals.path_of("one").read_text().splitlines()) == 4

    # Asked for three repeats of the same run: the two that are in the file are not played again.
    capsys.readouterr()
    records = await evals.run("one", ["account", "payment"], repeats=3, api_url=stack["api_url"])
    assert len(records) == 6 and capsys.readouterr().out.count("#3") == 2

    text = evals.report(records, earlier=records[:4])
    assert "Passed 6 of 6 that completed." in text and "Earlier run: passed 4 of 4 that completed." in text
    assert "What did not pass" not in text


def test_the_report_lists_what_did_not_pass():
    def row(scenario, outcome, problem=None, found=None):
        return {
            "run": "r", "model": "m", "commit": "abc", "scenario": scenario, "repeat": 1, "outcome": outcome, "problem": problem,
            "checks": [{"name": "no payment request", "passed": found is None, "found": found}], "usage": {"model_calls": 2}, "turn_seconds": [1.0, 3.0],
        }  # fmt: skip

    text = evals.report([row("account", "passed"), row("payment", "failed", found="1 payment requests were made"), row("decline", "not_completed", "a turn ended as stopped: time_limit")])
    assert "Passed 1 of 2 that completed. 1 did not complete." in text
    assert "payment #1: failed\n    no payment request: 1 payment requests were made" in text
    assert "decline #1: not completed: a turn ended as stopped: time_limit" in text
    assert "Usage: model calls 6" in text


async def test_the_terminal_client_plays_the_same_scenarios(api, stack):
    """`make demo`, as a process: the steps come from the one definition the eval uses."""
    client = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "telco.cli", "demo", "payment",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, env={**os.environ, "API_URL": stack["api_url"], "COLUMNS": "200"},
    )  # fmt: skip
    out, _ = await asyncio.wait_for(client.communicate(), 60)
    shown = out.decode()
    assert client.returncode == 0, shown
    assert "I'm C1002 and I want to pay my overdue bill" in shown and "approve with method 1" in shown
    assert "bill B1005 is Paid" in shown and "To see what was recorded: make show what=conversation id=" in shown


def test_an_interrupt_must_cut_a_real_models_reply_short():
    def played(model, *statuses):
        return c.Played(conversations=[{"turns": [{"status": status, "model": model} for status in statuses]}])

    check = c.interrupted_then_answered().run
    # A real model's reply takes seconds, so one that finished was not interrupted.
    assert check(played("anthropic:claude-haiku-5-5", "cancelled", "completed")) is None
    assert check(played("anthropic:claude-haiku-5-5", "completed", "completed")) == "the first turn was completed, not interrupted"
    # The scripted model's reply is over in milliseconds; the interrupt may arrive after it.
    assert check(played(SCRIPTED_MODEL, "completed", "completed")) is None
    assert check(played(SCRIPTED_MODEL, "cancelled", "completed")) is None
    # Whatever the model, the question asked after the interrupt must be answered.
    assert check(played(SCRIPTED_MODEL, "cancelled", "failed")) == "turn statuses were ['cancelled', 'failed']"
