"""The eval of summaries, on the scripted models: the long scenarios pass when their older turns are sent as a summary.

The worker runs with a low limit, as `make eval-compaction` runs it.
"""

import json

import pytest

from telco.evals import checks as c
from telco.evals import run as evals
from telco.scenarios import SCENARIOS, SHORTENED

ENV = {"COMPACTION_LIMITS": json.dumps({"default": {"trigger_tokens": 1500, "handoff_tokens": 900000}}), "COMPACTION_KEEP_RECENT_TURNS": 1}


@pytest.fixture(scope="module", autouse=True)
def low_limits(stack):
    stack["workers"].restart(**ENV)
    yield
    stack["workers"].restart()


@pytest.mark.parametrize("name", SHORTENED)
async def test_a_long_scenario_passes_when_its_older_turns_are_sent_as_a_summary(api, control, knowledge, name):
    record = await evals.play_once(api, "test", name, SCENARIOS[name], 1, compacted=control)
    assert record["outcome"] == "passed", (record["problem"], [check for check in record["checks"] if not check["passed"]])
    assert record["compacted"] is True and record["shortened"] is False
    assert record["checks"][-1] == {"name": "a later turn was sent a summary", "passed": True, "found": None}
    # The eval waited for each job, so every summary asked for was written before the next message.
    summed = evals.summarising([record])
    assert summed["written"] >= 1 and summed["failed"] == 0 and 1 <= summed["turns_sent_one"] < summed["turns"]
    (conversation,) = record["conversations"]
    assert conversation["summary_job"] is None
    assert f"Summaries of older turns: {summed['written']} written, 0 jobs failed" in evals.report([record])
    assert evals.mode([record]) == "compacted"
    json.dumps(record)


def test_the_check_says_why_no_turn_was_sent_a_summary():
    def played(decisions, sent=(None, None)):
        turns = [{"status": "completed", "compaction_id": one} for one in sent]
        return c.Played(conversations=[{"turns": turns, "context_decisions": decisions}])

    check = c.summary_sent().run
    written = {"kind": "compaction", "outcome": "compacted", "reason": None}
    failed = {"kind": "compaction", "outcome": "failed", "reason": "the model could not be reached"}
    assert check(played([written], sent=(None, "d1"))) is None
    assert check(played([])) == "no turn was sent a summary: none was asked for, so the conversation never reached the limit"
    # A decision about tool results is not one about a summary.
    assert check(played([{"kind": "elision", "outcome": "elided"}])).endswith("the conversation never reached the limit")
    assert check(played([failed, failed])) == "no turn was sent a summary: every job failed (the model could not be reached)"
    assert check(played([failed, written])) == "no turn was sent a summary: one was written, and no completed turn came after it"
    # A turn that was sent one and did not complete does not count.
    stopped = c.Played(conversations=[{"turns": [{"status": "stopped", "compaction_id": "d1"}], "context_decisions": [written]}])
    assert check(stopped).endswith("no completed turn came after it")
