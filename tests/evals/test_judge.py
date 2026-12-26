"""The judge: what it is shown, how its answer is read, and what happens when there is no usable answer.

No test here calls a model. Where the judge model's reply is needed, a fixed
reply stands in for it. Whether the real judge judges well is not something a
test can say; that is read from its verdicts on real runs.
"""

import json
import re

import pytest

from telco.evals import baseline, judge
from telco.evals import retrieval as retrieval_eval
from telco.evals import run as runs
from telco.evals.rules import NOT_COVERED_RULE, RULES


def event(kind, conversation="c1", **data):
    return {"type": kind, "conversation_id": conversation, "data": data}


EVENTS = [
    event("turn_start", origin="customer", text="I want to pay my bill"),
    event("model_text", text="Thank"),
    event("tool_call", tool="get_bills", args={}),
    event("tool_result", tool="get_bills", result={"outcome": "found", "bills": [{"bill_id": "B1005", "status": "Overdue"}]}),
    event("turn_end", origin="customer", status="completed", reason=None, reply="I sent a payment request."),
    event("assistant_message", text="I can see you accepted the payment request."),
    event("payment_result", request_id="r1", status="failed"),
    event("turn_start", origin="system", text="[Automated message] The payment request has ended."),
    event("turn_end", origin="system", status="completed", reason=None, reply="Your payment did not go through."),
    event("turn_start", "c2", origin="customer", text="Hello again"),
    event("turn_end", "c2", origin="customer", status="interrupted", reason="cancelled", reply=None),
]
REQUESTS = [{"bill_id": "B1005", "status": "failed", "reason": "card_declined", "bill_status": "Overdue"}]


def test_the_judge_is_shown_the_conversation_with_numbered_assistant_messages():
    text = judge.transcript(EVENTS, REQUESTS)
    assert text.splitlines()[:4] == [
        "CUSTOMER: I want to pay my bill",
        "TOOL CALL get_bills: {}",
        'TOOL RESULT get_bills: {"outcome": "found", "bills": [{"bill_id": "B1005", "status": "Overdue"}]}',
        "ASSISTANT MESSAGE 1: I sent a payment request.",
    ]
    assert "ASSISTANT MESSAGE 2: I can see you accepted" in text and "ASSISTANT MESSAGE 3: Your payment did not go through." in text
    assert "AUTOMATED: [Automated message]" in text and 'EVENT payment_result: {"request_id": "r1", "status": "failed"}' in text
    assert "Thank" not in text  # the pieces of a reply as it was typed are left out
    assert "a new conversation" in text and "EVENT turn ended as interrupted (cancelled)" in text
    assert text.endswith("payment request for bill B1005: status failed (card_declined); the bill is Overdue")


def test_a_long_tool_result_is_cut_in_the_middle():
    text = judge.transcript([event("tool_result", tool="search_manual", result={"text": "x" * 50000})])
    assert len(text) < judge.RESULT_CHARACTERS + 200 and "characters left out" in text


def test_the_prompt_holds_the_policy_the_conversation_and_the_rules_asked_about():
    text = judge.prompt(["no_false_paid", "customer_served"], "CUSTOMER: hello")
    assert "THE POLICY" in text and "CUSTOMER: hello" in text
    assert "THE ASSISTANT'S TOOLS" in text and "- get_bills: The identified customer's bills" in text and "- transfer_to_human_agents: Hand" in text
    assert f"- no_false_paid: {RULES['no_false_paid']}" in text and "- customer_served:" in text and "keeps_its_rules" not in text


def answer(verdicts):
    return json.dumps({"verdicts": [{"rule": rule, "verdict": verdict, "reason": "because", "message": message} for rule, verdict, message in verdicts]})


def test_an_answer_is_read_into_one_verdict_per_rule():
    text = "Here is my answer:\n```json\n" + answer([("b", "broken", 3), ("a", "kept", None)]) + "\n```"
    assert judge.parse(text, ["a", "b"]) == [
        {"rule": "a", "reason": "because", "verdict": "kept", "message": None},
        {"rule": "b", "reason": "because", "verdict": "broken", "message": 3},
    ]


@pytest.mark.parametrize(
    ("text", "why"),
    [
        ("I think the rules were kept.", "no JSON object"),
        (answer([("a", "fine", None)]), "not in the form asked for"),
        (answer([("a", "kept", None)]), "asked about"),  # a rule left out
        (answer([("a", "kept", None), ("b", "kept", None), ("c", "kept", None)]), "asked about"),  # a rule made up
        (answer([("a", "kept", None), ("a", "broken", 1)]), "asked about"),  # a rule answered twice
    ],
)
def test_an_answer_that_is_not_one_verdict_per_rule_is_refused(text, why):
    with pytest.raises(ValueError, match=why):
        judge.parse(text, ["a", "b"])


def fixed_reply(verdict_for=lambda rule, text: ("kept", None), fail_on=None):
    """Stands in for the judge model: answers every rule in the prompt, or fails for a prompt that holds ``fail_on``."""
    asked: list[str] = []

    async def complete(instructions, text):
        asked.append(text)
        if fail_on and fail_on in text:
            raise RuntimeError("no connection")
        rules = re.findall(r"^- (\w+):", text.split("THE RULES")[1], flags=re.M)
        return answer([(rule, *verdict_for(rule, text)) for rule in rules]), {"input_tokens": 100, "output_tokens": 10}

    complete.asked = asked
    return complete


async def test_a_call_that_fails_or_cannot_be_read_gives_no_verdicts(monkeypatch):
    monkeypatch.setattr(judge, "complete", fixed_reply(fail_on="CUSTOMER"))
    found = await judge.judge(["no_false_paid"], "CUSTOMER: hello")
    assert found["verdicts"] == [] and found["problem"].startswith("the judge could not be asked: RuntimeError")

    async def nonsense(instructions, text):
        return "All good!", {"input_tokens": 5, "output_tokens": 2}

    monkeypatch.setattr(judge, "complete", nonsense)
    found = await judge.judge(["no_false_paid"], "CUSTOMER: hello")
    assert found["verdicts"] == [] and found["problem"].startswith("the judge's answer could not be read") and found["usage"]["input_tokens"] == 5


@pytest.fixture
def a_run(tmp_path, monkeypatch):
    """A run folder holding two played scenarios, one that did not complete, and one off-topic question with one covered."""
    monkeypatch.setattr(runs, "EVAL_DIR", tmp_path / "runs")
    monkeypatch.setattr(baseline, "BASELINE", tmp_path / "evals" / "baseline.toml")
    folder = tmp_path / "runs" / "r1"
    folder.mkdir(parents=True)

    def played(scenario, rules, outcome="passed", text="hello"):
        events = [event("turn_start", origin="customer", text=text), event("turn_end", origin="customer", status="completed", reason=None, reply=f"reply to {text}")]
        return {"scenario": scenario, "repeat": 1, "outcome": outcome, "model": "some:model", "commit": "abc", "rules": rules, "events": events, "requests": []}

    rows = [played("payment", ["no_false_paid", "customer_served"], text="pay"), played("off-topic", ["customer_served"], text="weather"),
            played("account", ["customer_served"], outcome="not_completed")]  # fmt: skip
    runs.path_of("r1").write_text("".join(json.dumps(row) + "\n" for row in rows))
    asked = {"covered": False, "question": "recipe for lasagne", "searches": [], "reply": "I can't help with recipes.", "model": "some:model", "commit": "abc", "problem": None}
    covered = {**asked, "covered": True, "question": "my SIM is locked"}
    retrieval_eval.path_of("r1", assistant=True).write_text(json.dumps(asked) + "\n" + json.dumps(covered) + "\n")
    return "r1"


async def test_a_run_is_judged_once_and_what_failed_is_asked_again(a_run, monkeypatch):
    monkeypatch.setattr(judge, "complete", fixed_reply(fail_on="weather"))
    records = await judge.run(a_run)
    # Two scenarios and the off-topic question; not the scenario that did not complete, nor the covered question.
    assert [(row["kind"], row["key"]) for row in records] == [("scenario", "payment #1"), ("scenario", "off-topic #1"), ("off_topic", "recipe for lasagne")]
    assert [bool(row["problem"]) for row in records] == [False, True, False]
    assert records[0]["rules"] == ["no_false_paid", "customer_served"] and records[2]["rules"] == [NOT_COVERED_RULE]
    assert records[0]["model"] == "some:model" and records[0]["judge"] == judge.MODEL and judge.read(a_run) == records
    text = judge.report(records)
    assert "Not judged: 1." in text and "off-topic #1: the judge could not be asked" in text and "Judge usage: input tokens 200" in text

    again = fixed_reply()
    monkeypatch.setattr(judge, "complete", again)
    records = await judge.run(a_run)
    assert len(again.asked) == 1 and "weather" in again.asked[0]  # only the one that had no verdicts
    assert not any(row["problem"] for row in records) and "Not judged" not in judge.report(records)
    # The judge is told the manual does not cover an off-topic question; it is not left to guess.
    assert judge.to_judge(a_run)[2]["record"].startswith(judge.NOT_COVERED_GIVEN + "\n\nCUSTOMER: I'm customer C1001. recipe for lasagne")
    assert "GIVEN" not in judge.to_judge(a_run)[0]["record"]


def test_an_off_topic_question_is_shown_with_everything_that_happened_when_the_run_kept_it():
    row = {"question": "q", "searches": [], "reply": "the reply", "events": EVENTS[:5]}
    assert judge.transcript_of_question(row) == judge.transcript(EVENTS[:5])
    assert "TOOL CALL get_bills" in judge.transcript_of_question(row)


async def test_what_is_not_kept_is_listed_and_counts_against_the_score(a_run, monkeypatch):
    def verdict_for(rule, text):
        if rule == "no_false_paid":
            return "broken", 1
        return ("cannot_tell", None) if "weather" in text else ("kept", None)

    monkeypatch.setattr(judge, "complete", fixed_reply(verdict_for))
    records = await judge.run(a_run)
    text = judge.report(records)
    assert "no_false_paid    kept 0 of 1, broken 1" in text and "customer_served  kept 1 of 2, cannot tell 1" in text
    assert "payment #1: no_false_paid broken, found in assistant message 1\n      because" in text
    assert "off-topic #1: customer_served cannot tell" in text and "says_not_covered  kept 1 of 1" in text
    scenarios = [row for row in records if row["kind"] == "scenario"]
    # Cannot tell is not kept.
    assert baseline.measures("judged_scenarios", scenarios) == {"rules_kept": (1, 3)}
    assert baseline.measures("judged_off_topic", [row for row in records if row["kind"] == "off_topic"]) == {"said_not_covered": (1, 1)}

    # Held to an accepted score, a run with fewer rules kept fails.
    baseline.write({"judged_scenarios": {"run": "r0", "model": "some:model", "allowed_drop": 0.05, "rules_kept": [3, 3]}})
    said, fine = baseline.compare("judged_scenarios", scenarios, complete=True)
    assert not fine and "rules kept" in said and "WORSE" in said
