"""The good scores, and whether a run has fallen below them.

    python -m telco.evals.baseline accept RUN

The baseline is one small file in git, ``evals/baseline.toml``: for each kind
of eval, the scores of a run a person accepted, and how far below them a
later run may fall before it fails (``allowed_drop``, in points of a rate:
0.05 is five in a hundred). Raising or lowering the bar is a commit.

Every eval run ends by comparing itself with the baseline, and exits with an
error when a score is below it. Two kinds of run are not compared, and say
so: one on a different model from the baseline's, and one that did not play
the whole set.

The search gives the same answer every time, so its allowed drop is 0. A
model does not, so a score that depends on how it words a search is allowed
a small drop. A new baseline for the scenarios allows none; the one in the
file was set by hand to seven points after ten repeats showed one scenario
in sixteen failing in two runs of ten, each time for a missing reference.

Two of the scores are a judge model's (``judge.py``): how many of the
scenarios' rules were kept, and how many off-topic questions the assistant
said it does not cover. A verdict of cannot tell counts as not kept.
"""

from __future__ import annotations

import os
import sys
import tomllib
from datetime import date
from pathlib import Path
from typing import Any

BASELINE = Path(os.environ.get("EVAL_BASELINE", "evals/baseline.toml"))
# The kinds of eval, the title each is reported under, and the drop a new baseline of that kind allows.
KINDS = {
    "scenarios": ("the scenarios", 0.0),
    # The long scenarios, played against a worker with low size limits, so that old tool results reach the model as markers.
    "scenarios_shortened": ("the long scenarios, shortened", 0.0),
    # The same scenarios, played against a worker with low limits for summaries, so that older turns reach the model as one.
    "scenarios_compacted": ("the long scenarios, summarised", 0.0),
    "retrieval": ("the search, asked directly", 0.0),
    "retrieval_assistant": ("the search, through the assistant", 0.05),
    "judged_scenarios": ("the scenarios' rules, judged", 0.05),
    "judged_scenarios_shortened": ("the long scenarios' rules, shortened, judged", 0.05),
    "judged_scenarios_compacted": ("the long scenarios' rules, summarised, judged", 0.05),
    # Fifteen questions: this lets one of them go the other way.
    "judged_off_topic": ("off-topic questions, judged", 0.07),
}
NAMES = {
    "passed": "scenarios that passed",
    "found": "a section that answers was returned",
    "first": "it was the first one returned",
    "off_topic_nothing": "off-topic questions given nothing",
    "found_when_searched": "found, of those it searched for",
    "first_when_searched": "first, of those it searched for",
    "rules_kept": "rules kept",
    "said_not_covered": "said it is not covered",
}
HEADER = """\
# The good scores. Each eval run is compared with these and fails below them.
# Written by `make eval-accept run=<id>` from a run a person accepted; commit
# the change. A score is [count, out of]. allowed_drop is how far a run's
# rate may fall below the score's before it fails: 0.05 is five in a hundred.
"""

Score = tuple[int, int]


def measures(kind: str, records: list[dict[str, Any]]) -> dict[str, Score]:
    """The scores of a run, each as (count, out of)."""
    if kind.startswith("scenarios"):
        completed = [row for row in records if row["outcome"] != "not_completed"]
        return {"passed": (sum(row["outcome"] == "passed" for row in completed), len(completed))}
    if kind.startswith("judged_"):
        verdicts = [verdict["verdict"] for row in records if not row["problem"] for verdict in row["verdicts"]]
        return {"said_not_covered" if kind == "judged_off_topic" else "rules_kept": (verdicts.count("kept"), len(verdicts))}
    records = [row for row in records if not row.get("problem")]
    covered = [row for row in records if row["covered"]]
    others = [row for row in records if not row["covered"]]
    quiet = (sum(not row["returned"] for row in others), len(others))
    if kind == "retrieval":
        return {
            "found": (sum(bool(row["place"]) for row in covered), len(covered)),
            "first": (sum(row["place"] == 1 for row in covered), len(covered)),
            "off_topic_nothing": quiet,
        }
    searched = [row for row in covered if row["searches"]]
    # Whether an off-topic question was handled well is the judge's to say, from the reply; whether the
    # assistant happened to search for it is not a fault.
    return {
        "found_when_searched": (sum(bool(row["place"]) for row in searched), len(searched)),
        "first_when_searched": (sum(row["place"] == 1 for row in searched), len(searched)),
    }


def kind_of_scenarios(played: list[dict[str, Any]]) -> str:
    """Which baseline a run of the scenarios is held to, from how it was played."""
    from . import run as runs

    return f"scenarios_{runs.mode(played)}" if runs.mode(played) else "scenarios"


def model_of(records: list[dict[str, Any]]) -> str | None:
    return next((row["model"] for row in records if row.get("model")), None)


def load() -> dict[str, Any]:
    return tomllib.loads(BASELINE.read_text()) if BASELINE.exists() else {}


def _rate(score: Score | list[int]) -> float:
    return score[0] / score[1] if score[1] else 0.0


def _show(score: Score | list[int]) -> str:
    return f"{score[0]} of {score[1]} ({_rate(score):.0%})"


def compare(kind: str, records: list[dict[str, Any]], complete: bool) -> tuple[str, bool]:
    """What to print under a run's report, and whether the run is at or above the baseline."""
    title = f"Against the baseline for {KINDS[kind][0]}"
    good = load().get(kind)
    if not good:
        return f"{title}: there is none. To accept a run as the good score: make eval-accept run=<id>", True
    if good.get("model") != model_of(records):
        return f"{title}: not compared. The baseline is for {good.get('model')}, this run used {model_of(records)}.", True
    if not complete:
        return f"{title}: not compared. This run did not play the whole set.", True

    allowed = float(good.get("allowed_drop", 0.0))
    lines = [f"{title} (run {good.get('run')}, commit {good.get('commit') or 'unknown'}, accepted {good.get('accepted')}):"]
    fine = True
    for name, now in measures(kind, records).items():
        was = good.get(name)
        if was is None:
            continue
        if _rate(now) < _rate(was) - allowed - 1e-9:
            verdict, fine = "WORSE", False
        else:
            verdict = "better" if _rate(now) > _rate(was) + 1e-9 else ("same" if tuple(now) == tuple(was) else "within the allowed drop")
        lines.append(f"  {NAMES[name]:<38} baseline {_show(was):<18} now {_show(now):<18} {verdict}")
    if allowed:
        lines.append(f"  A score may fall {allowed:.0%} below the baseline before the run fails.")
    lines.append("At or above the baseline." if fine else "BELOW THE BASELINE.")
    return "\n".join(lines), fine


def write(sections: dict[str, Any]) -> None:
    def value(item: Any) -> str:
        if isinstance(item, (list, tuple)):
            return f"[{', '.join(str(n) for n in item)}]"
        return str(item) if isinstance(item, (int, float)) else '"' + str(item).replace("\\", "\\\\").replace('"', '\\"') + '"'

    text = HEADER
    for kind in KINDS:
        if kind in sections:
            text += f"\n[{kind}]  # {KINDS[kind][0]}\n" + "".join(f"{key} = {value(item)}\n" for key, item in sections[kind].items() if item is not None)
    BASELINE.parent.mkdir(parents=True, exist_ok=True)
    BASELINE.write_text(text)


def accept(run: str) -> list[str]:
    """Make this run's scores the baseline, for each kind of eval the run holds. Returns what it did, a line each."""
    from ..scenarios import SCENARIOS, SHORTENED
    from . import judge, retrieval
    from . import run as runs
    from .questions import NOT_COVERED, QUESTIONS

    everything = {question.text for question in QUESTIONS} | set(NOT_COVERED)
    played = runs.read(run) if runs.path_of(run).exists() else []
    # A run of the scenarios is of one kind: played with the usual limits, or with low ones for elision or for summaries.
    scenarios = kind_of_scenarios(played)
    held = {
        scenarios: (runs.path_of(run), lambda rows: {row["scenario"] for row in rows} == set(SHORTENED if runs.mode(played) else SCENARIOS)),
        "retrieval": (retrieval.path_of(run), lambda rows: {row["question"] for row in rows} == everything),
        "retrieval_assistant": (retrieval.path_of(run, assistant=True), lambda rows: {row["question"] for row in rows} == everything),
    }
    judged = judge.read(run)
    for kind, name in (("scenario", f"judged_{scenarios}"), ("off_topic", "judged_off_topic")):
        held[name] = (judge.path_of(run), lambda rows, kind=kind: judge.complete_set(run, rows, kind))
    sections, said = load(), []
    for kind, (file, whole) in held.items():
        if not file.exists():
            continue
        if kind.startswith("judged_"):
            rows = [row for row in judged if row["kind"] == ("off_topic" if kind == "judged_off_topic" else "scenario")]
            if not rows:
                continue
        elif kind.startswith("scenarios"):
            rows = played
        else:
            rows = retrieval.read(run, assistant=kind == "retrieval_assistant")
        if not whole(rows):
            said.append(f"{KINDS[kind][0]}: not accepted, the run did not play the whole set")
            continue
        scores = measures(kind, rows)
        sections[kind] = {
            "run": run,
            "commit": rows[0].get("commit"),
            "accepted": date.today().isoformat(),
            "model": model_of(rows),
            "judge": rows[0].get("judge"),
            # A bar that was set by hand stays as it was set.
            "allowed_drop": sections.get(kind, {}).get("allowed_drop", KINDS[kind][1]),
            **{name: list(score) for name, score in scores.items()},
        }
        said.append(f"{KINDS[kind][0]}: " + ", ".join(f"{NAMES[name]} {_show(score)}" for name, score in scores.items()))
    if not said:
        sys.exit(f"no such run: {runs.path_of(run).parent}")
    write(sections)
    return said


def main() -> int:
    if len(sys.argv) != 3 or sys.argv[1] != "accept":
        sys.exit("usage: python -m telco.evals.baseline accept RUN")
    print(f"The baseline in {BASELINE} is now:")
    for line in accept(sys.argv[2]):
        print(f"  {line}")
    print("Commit the file to keep it.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
