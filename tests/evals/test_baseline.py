"""The baseline: a run at or above the accepted scores is fine, one below them fails, and two kinds of run are not compared."""

import json

import pytest

from telco.evals import baseline
from telco.evals import retrieval as retrieval_eval
from telco.evals import run as runs
from telco.evals.questions import NOT_COVERED, QUESTIONS
from telco.scenarios import SCENARIOS


@pytest.fixture
def files(tmp_path, monkeypatch):
    monkeypatch.setattr(baseline, "BASELINE", tmp_path / "evals" / "baseline.toml")
    monkeypatch.setattr(runs, "EVAL_DIR", tmp_path / "runs")
    return tmp_path


def scenario_rows(failed=(), model="some:model", names=tuple(SCENARIOS)):
    return [{"scenario": name, "outcome": "failed" if name in failed else "passed", "model": model, "commit": "abc"} for name in names]


def question_rows(found, first, quiet, through="search", searched=None, model=None):
    """``found`` of the covered questions were answered, ``first`` of them in first place; ``quiet`` off-topic ones got nothing."""
    rows = []
    for n, question in enumerate(QUESTIONS):
        place = 1 if n < first else (2 if n < found else None)
        asked = searched is None or n < searched
        hits = [{"section": "x"}] if asked else []
        rows.append({"question": question.text, "covered": True, "place": place if asked else None, "returned": hits, "searches": [{"query": "q", "returned": hits}] if asked else [], "through": through, "model": model, "commit": "abc"})  # fmt: skip
    for n, text in enumerate(NOT_COVERED):
        hits = [] if n < quiet else [{"section": "x"}]
        rows.append({"question": text, "covered": False, "place": None, "returned": hits, "searches": [{"query": "q", "returned": hits}], "through": through, "model": model, "commit": "abc"})  # fmt: skip
    return rows


def keep(file, rows):
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text("".join(json.dumps(row) + "\n" for row in rows))


def test_with_no_baseline_a_run_is_not_held_to_one(files):
    said, fine = baseline.compare("scenarios", scenario_rows(), complete=True)
    assert fine and "there is none" in said and "make eval-accept run=<id>" in said


def test_an_accepted_run_becomes_the_bar_and_a_run_below_it_fails(files):
    keep(runs.path_of("good"), scenario_rows())
    keep(retrieval_eval.path_of("good"), question_rows(found=77, first=34, quiet=6))
    said = baseline.accept("good")
    assert said == [
        "the scenarios: scenarios that passed 16 of 16 (100%)",
        "the search, asked directly: a section that answers was returned 77 of 101 (76%), it was the first one returned 34 of 101 (34%), off-topic questions given nothing 6 of 15 (40%)",
    ]
    held = baseline.load()
    assert held["retrieval"]["found"] == [77, 101] and held["retrieval"]["allowed_drop"] == 0.0 and held["retrieval"]["run"] == "good"
    assert held["scenarios"]["model"] == "some:model" and "retrieval_assistant" not in held

    assert baseline.compare("scenarios", scenario_rows(), complete=True)[1]
    said, fine = baseline.compare("scenarios", scenario_rows(failed=("payment",)), complete=True)
    assert not fine and "baseline 16 of 16 (100%)" in said and "now 15 of 16 (94%)" in said and "WORSE" in said and said.endswith("BELOW THE BASELINE.")

    # The search is allowed no drop: one question fewer fails; more is better.
    said, fine = baseline.compare("retrieval", question_rows(found=76, first=40, quiet=6), complete=True)
    assert not fine and said.count("WORSE") == 1 and said.count("better") == 1 and said.count("same") == 1
    assert baseline.compare("retrieval", question_rows(found=80, first=34, quiet=9), complete=True)[1]


def test_a_score_that_depends_on_the_model_may_fall_a_little(files):
    keep(retrieval_eval.path_of("good", assistant=True), question_rows(found=70, first=45, quiet=10, through="assistant", searched=80, model="some:model"))
    baseline.accept("good")
    assert baseline.load()["retrieval_assistant"]["allowed_drop"] == 0.05
    assert baseline.load()["retrieval_assistant"]["found_when_searched"] == [70, 80]

    def rows(found):
        return question_rows(found=found, first=45, quiet=10, through="assistant", searched=80, model="some:model")

    said, fine = baseline.compare("retrieval_assistant", rows(67), complete=True)  # 84% against 88%
    assert fine and "within the allowed drop" in said and "may fall 5% below" in said
    assert not baseline.compare("retrieval_assistant", rows(65), complete=True)[1]  # 81%


def test_another_model_or_part_of_the_set_is_not_compared(files):
    keep(runs.path_of("good"), scenario_rows())
    baseline.accept("good")
    said, fine = baseline.compare("scenarios", scenario_rows(failed=("payment",), model="fake-agent"), complete=True)
    assert fine and "not compared. The baseline is for some:model, this run used fake-agent." in said
    said, fine = baseline.compare("scenarios", scenario_rows(failed=("payment",)), complete=False)
    assert fine and "did not play the whole set" in said


def test_accepting_keeps_a_bar_set_by_hand_and_refuses_part_of_a_set(files):
    keep(runs.path_of("good"), scenario_rows())
    baseline.accept("good")
    text = baseline.BASELINE.read_text().replace("allowed_drop = 0.0", "allowed_drop = 0.1")
    baseline.BASELINE.write_text(text)
    keep(runs.path_of("later"), scenario_rows())
    baseline.accept("later")
    assert baseline.load()["scenarios"]["allowed_drop"] == 0.1 and baseline.load()["scenarios"]["run"] == "later"

    keep(runs.path_of("part"), scenario_rows(names=("payment",)))
    assert baseline.accept("part") == ["the scenarios: not accepted, the run did not play the whole set"]
    assert baseline.load()["scenarios"]["run"] == "later"
    with pytest.raises(SystemExit):
        baseline.accept("no-such-run")


def test_a_run_played_shortened_has_a_baseline_of_its_own(files):
    from telco.scenarios import SHORTENED

    def rows(failed=(), names=SHORTENED):
        return [{**row, "shortened": True} for row in scenario_rows(failed=failed, names=names)]

    # Accepting a full run sets the bar for the scenarios only; accepting a shortened run sets its own and leaves that one alone.
    keep(runs.path_of("full"), scenario_rows())
    assert baseline.accept("full") == [f"the scenarios: scenarios that passed {len(SCENARIOS)} of {len(SCENARIOS)} (100%)"]
    keep(runs.path_of("short"), rows())
    assert baseline.accept("short") == ["the long scenarios, shortened: scenarios that passed 2 of 2 (100%)"]
    held = baseline.load()
    assert held["scenarios"]["run"] == "full" and held["scenarios_shortened"]["run"] == "short" and held["scenarios_shortened"]["passed"] == [2, 2]

    # Each kind of run is compared with its own bar.
    said, fine = runs.against_the_baseline(rows(failed=("long-support",)))
    assert not fine and "the long scenarios, shortened" in said and "BELOW THE BASELINE." in said
    said, fine = runs.against_the_baseline(rows())
    assert fine and "At or above the baseline." in said
    said, fine = runs.against_the_baseline(scenario_rows())
    assert fine and "Against the baseline for the scenarios (run full" in said
    # One of the two long scenarios is not the whole set.
    said, fine = runs.against_the_baseline(rows(names=("long-support",)))
    assert fine and "did not play the whole set" in said
    keep(runs.path_of("half"), rows(names=("long-support",)))
    assert baseline.accept("half") == ["the long scenarios, shortened: not accepted, the run did not play the whole set"]


def test_a_run_sent_summaries_has_baselines_of_its_own_for_its_checks_and_its_judged_rules(files):
    from telco.evals import judge
    from telco.scenarios import SHORTENED

    def rows(failed=()):
        return [
            {**row, "compacted": True, "repeat": 1, "rules": ["customer_served"], "events": [], "requests": []}
            for row in scenario_rows(failed=failed, names=SHORTENED)
        ]

    def judged(verdicts):
        return [
            {"kind": "scenario", "key": f"{name} #1", "problem": None, "model": "some:model", "commit": "abc", "judge": "a:judge",
             "verdicts": [{"rule": "customer_served", "verdict": verdict}]}
            for name, verdict in zip(SHORTENED, verdicts)
        ]  # fmt: skip

    keep(runs.path_of("full"), scenario_rows())
    baseline.accept("full")
    keep(runs.path_of("summed"), rows())
    keep(judge.path_of("summed"), judged(["kept", "kept"]))
    assert baseline.accept("summed") == [
        "the long scenarios, summarised: scenarios that passed 2 of 2 (100%)",
        "the long scenarios' rules, summarised, judged: rules kept 2 of 2 (100%)",
    ]
    held = baseline.load()
    assert held["scenarios"]["run"] == "full" and "scenarios_shortened" not in held and "judged_scenarios" not in held
    assert held["scenarios_compacted"]["passed"] == [2, 2] and held["judged_scenarios_compacted"]["rules_kept"] == [2, 2]

    # Its checks and its judged rules are each held to their own bar.
    said, fine = runs.against_the_baseline(rows(failed=("long-payment",)))
    assert not fine and "the long scenarios, summarised" in said and "BELOW THE BASELINE." in said
    said, fine = judge.against_the_baseline("summed", judged(["kept", "kept"]))
    assert fine and "the long scenarios' rules, summarised, judged" in said and "At or above the baseline." in said
    said, fine = judge.against_the_baseline("summed", judged(["kept", "broken"]))
    assert not fine and "BELOW THE BASELINE." in said
