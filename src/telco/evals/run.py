"""Run the eval, or report on a run.

    python -m telco.evals.run [--repeats N] [--scenario NAME ...] [--run ID] [--shortened | --compacted]
    python -m telco.evals.run report RUN [EARLIER_RUN]

A run plays every scenario ``N`` times against the running system, whatever
model its worker is set to, and checks each one. It writes one line per
played scenario to ``EVAL_DIR/<run>/conversations.jsonl``: the checks, the
usage, and everything the API recorded, so a played scenario can be read or
judged later without playing it again. That folder is run-time output, like
the logs, and is not in git.

Before each scenario that changes data, and at the start and end of the run,
the data is put back to its seed state, exactly as `make reset` does: the
conversations in the system are emptied. Scenarios that only read are played
several at a time.

A run that was stopped can be continued with ``--run ID``: what is already in
its file is not played again.

The run ends by comparing itself with the accepted scores (``baseline.py``).
It exits with an error if any scenario did not pass, or if it is below them.

``--shortened`` is for a worker running with low size limits (`make
eval-elision` starts one): it plays the long scenarios, which then have old
tool results sent to the model as markers, and adds a check that this
happened. Such a run has a baseline of its own.

``--compacted`` is for a worker running with low limits for summaries (`make
eval-compaction` starts one): it plays the same long scenarios, which then
have their older turns sent to the model as a summary, and adds a check that
a turn was sent one. A summary is written by a job no turn waits for, so in
this mode the eval waits, after each turn, for the job that turn's end asked
for. The next turn is then sent the summary, and two runs are sent the same
things. That is the one place the eval reads DBOS; everything else it knows
comes from the API. It too has a baseline of its own.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from .. import db, seed
from ..config import settings
from ..context import summaries
from ..control import Control
from ..scenarios import SCENARIOS, SHORTENED, Scenario, play
from . import baseline
from . import checks as c
from .player import NotCompleted, Player

VERSION = 1
EVAL_DIR = Path(os.environ.get("EVAL_DIR", "eval-runs"))
# How long the eval waits for one step of a scenario: a turn, or a payment and the turn that follows it.
STEP_SECONDS = float(os.environ.get("EVAL_STEP_SECONDS", "300"))
# Scenarios that only read are played this many at a time.
PARALLEL = int(os.environ.get("EVAL_PARALLEL", "4"))
# A turn that ended for one of these reasons says the system or the model's provider failed, not that the model chose badly.
NOT_THE_MODEL = {"time_limit", "agent_error"}


def new_run_id() -> str:
    return f"{datetime.now(timezone.utc):%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"


def path_of(run: str) -> Path:
    return EVAL_DIR / run / "conversations.jsonl"


def read(run: str) -> list[dict[str, Any]]:
    file = path_of(run)
    if not file.exists():
        sys.exit(f"no such run: {file}")
    return [json.loads(line) for line in file.read_text().splitlines() if line.strip()]


# ---------------------------------------------------------------- playing


async def reset() -> None:
    """Seed data, no conversations, no payment requests, and a mock provider with no charges or faults: what `make reset` does."""
    await seed.seed(reset=True)
    async with httpx.AsyncClient(base_url=settings.provider_base_url, timeout=10) as provider:
        (await provider.post("/admin/reset")).raise_for_status()


def after_its_summary(control: Control) -> Any:
    """What to wait for after each turn of a run that is to be sent summaries: the job the turn's end asked for, if any."""

    async def wait(turn_id: str) -> None:
        try:
            await control.result(turn_id)  # the turn's workflow has ended, so a summary was asked for or was not
            job = summaries.decision_id(turn_id)
            if await control.dbos.list_workflows_async(workflow_ids=[job], load_input=False, load_output=False):
                await control.result(job)
        except Exception:  # a turn or a job that ended in an error is on record as that; the scenario is played on
            return

    return wait


async def play_once(
    api: httpx.AsyncClient, run: str, name: str, scenario: Scenario, repeat: int, shortened: bool = False, compacted: Control | None = None
) -> dict[str, Any]:  # fmt: skip
    """Play one scenario and check it. Never raises: whatever went wrong is in the record.

    ``shortened``: the worker is running with low size limits, and the scenario must have had tool results replaced.
    ``compacted``: it is running with low limits for summaries, and a turn must have been sent one. The value is
    what the eval reads DBOS with, to wait for each summary job.
    """
    started, clock = datetime.now(timezone.utc), time.monotonic()
    player = Player(api, STEP_SECONDS, after_its_summary(compacted) if compacted else None)
    problem: str | None = None
    try:
        await player.start()
        if not await play(scenario, player):
            problem = "no payment request was waiting to be answered"
    except NotCompleted as stopped:
        problem = str(stopped)
    except httpx.HTTPError as error:
        problem = f"the API could not be reached: {type(error).__name__}"
    try:
        played = await player.played()
    except (httpx.HTTPError, ValueError) as error:
        problem = problem or f"what was recorded could not be read: {type(error).__name__}"
        played = None

    checks: list[dict[str, Any]] = []
    turns: list[dict[str, Any]] = played.turns if played else []
    if played:
        for check in (*scenario.checks, *((c.results_replaced(),) if shortened else ()), *((c.summary_sent(),) if compacted else ())):
            found = check.run(played)
            checks.append({"name": check.name, "passed": found is None, "found": found})
    broken = [f"{turn['status']}: {turn['reason']}" for turn in turns if turn["reason"] in NOT_THE_MODEL]
    if problem is None and broken:
        problem = f"a turn ended as {broken[0]}"
    # No payment request to answer is the model's doing; anything else that stopped the scenario is not.
    if problem and not problem.startswith("no payment request"):
        outcome = "not_completed"
    else:
        outcome = "passed" if problem is None and all(check["passed"] for check in checks) else "failed"

    usage: dict[str, int] = {}
    for turn in turns:
        for key, value in (turn["usage"] or {}).items():
            usage[key] = usage.get(key, 0) + (value or 0)
    return {
        "v": VERSION,
        "run": run,
        "scenario": name,
        "repeat": repeat,
        "shortened": shortened,
        "compacted": compacted is not None,
        "commit": os.environ.get("EVAL_COMMIT") or None,
        "model": next((turn["model"] for turn in turns if turn["model"]), None),
        "started_at": started.isoformat(),
        "seconds": round(time.monotonic() - clock, 3),
        "outcome": outcome,
        "problem": problem,
        "checks": checks,
        "rules": list(scenario.rules),
        "usage": usage,
        "turn_seconds": [_seconds(turn) for turn in turns if turn["finished_at"]],
        "conversations": played.conversations if played else [],
        "requests": played.requests if played else [],
        "events": played.events if played else player.events,
    }


def _seconds(turn: dict[str, Any]) -> float:
    """From the message being accepted to the turn's end, so time spent waiting in the queue counts."""
    return round((datetime.fromisoformat(turn["finished_at"]) - datetime.fromisoformat(turn["created_at"])).total_seconds(), 3)


def shortening(records: list[dict[str, Any]]) -> dict[str, Any]:
    """What was sent to the model shortened in these records: the decisions by outcome, and per tool the results replaced.

    ``called_again`` counts the replaced results whose tool was called again
    in the turn of the decision or a later one. For an account read that is
    the result being fetched a second time: the cost of having replaced it.
    """
    outcomes: dict[str, int] = {}
    tools: dict[str, dict[str, int]] = {}
    for record in records:
        for conversation in record.get("conversations", []):
            order = {turn["turn_id"]: at for at, turn in enumerate(conversation["turns"])}
            calls = [
                (order[event["data"]["turn_id"]], event["data"]["tool"])
                for event in record.get("events", [])
                if event["type"] == "tool_call" and event["data"].get("turn_id") in order
            ]
            for decision in conversation.get("context_decisions", []):
                if decision.get("kind", "elision") != "elision":  # a decision about a summary replaces no tool result
                    continue
                outcomes[decision["outcome"]] = outcomes.get(decision["outcome"], 0) + 1
                for replaced in decision["replacements"]:
                    tool = tools.setdefault(replaced["tool"], {"replaced": 0, "called_again": 0})
                    tool["replaced"] += 1
                    tool["called_again"] += any(at >= order[decision["turn_id"]] and name == replaced["tool"] for at, name in calls)
    return {"decisions": outcomes, "tools": tools}


def summarising(records: list[dict[str, Any]]) -> dict[str, int]:
    """Summaries in these records: how many were written, how many jobs failed, and how many turns were sent one."""
    decisions = [
        decision for record in records for conversation in record.get("conversations", [])
        for decision in conversation.get("context_decisions", []) if decision.get("kind") == "compaction"
    ]  # fmt: skip
    turns = [turn for record in records for conversation in record.get("conversations", []) for turn in conversation["turns"]]
    return {
        "written": sum(decision["outcome"] == "compacted" for decision in decisions),
        "failed": sum(decision["outcome"] == "failed" for decision in decisions),
        "turns_sent_one": sum(bool(turn.get("compaction_id")) for turn in turns),
        "turns": len(turns),
    }


def mode(records: list[dict[str, Any]]) -> str:
    """How a run was played: "" with the usual limits, or with low ones, "shortened" or "compacted"."""
    if any(record.get("compacted") for record in records):
        return "compacted"
    return "shortened" if any(record.get("shortened") for record in records) else ""


async def run(
    run: str, names: list[str], repeats: int, api_url: str = settings.api_url, shortened: bool = False, compacted: bool = False
) -> list[dict[str, Any]]:  # fmt: skip
    file = path_of(run)
    file.parent.mkdir(parents=True, exist_ok=True)
    done = {(record["scenario"], record["repeat"]) for record in read(run)} if file.exists() else set()
    if done:
        print(f"continuing run {run}: {len(done)} already played")

    def keep(record: dict[str, Any]) -> None:
        with file.open("a") as out:
            out.write(json.dumps(record) + "\n")
        mark = {"passed": "pass", "failed": "FAIL", "not_completed": "not completed"}[record["outcome"]]
        print(f"  {record['scenario']} #{record['repeat']}: {mark}" + (f" ({record['problem']})" if record["problem"] else ""), flush=True)

    limit = asyncio.Semaphore(PARALLEL)
    control = Control(settings) if compacted else None
    async with httpx.AsyncClient(base_url=api_url, timeout=30) as api:
        try:
            await api.get("/health")
        except httpx.TransportError:
            sys.exit("The assistant is not running. Start it with: make up")

        async def one(name: str, repeat: int) -> None:
            async with limit:
                keep(await play_once(api, run, name, SCENARIOS[name], repeat, shortened, control))

        try:
            for repeat in range(1, repeats + 1):
                todo = [name for name in names if (name, repeat) not in done]
                if not todo:
                    continue
                await reset()
                await asyncio.gather(*(one(name, repeat) for name in todo if not SCENARIOS[name].changes_data))
                for name in todo:
                    if SCENARIOS[name].changes_data:
                        await reset()
                        await one(name, repeat)
        finally:
            await reset()
            await db.close()
            if control:
                control.close()
    return read(run)


# ---------------------------------------------------------------- reporting


def report(records: list[dict[str, Any]], earlier: list[dict[str, Any]] | None = None) -> str:
    if not records:
        return "nothing was played"
    first = records[0]
    lines = [f"Run {first['run']}   model {first['model']}   commit {first['commit'] or 'unknown'}   {len(records)} played"]
    if earlier:
        lines.append(f"compared with run {earlier[0]['run']}   model {earlier[0]['model']}   commit {earlier[0]['commit'] or 'unknown'}")
    lines.append("")

    def tally(rows: list[dict[str, Any]], name: str) -> str:
        mine = [row for row in rows if row["scenario"] == name]
        if not mine:
            return "-"
        completed = [row for row in mine if row["outcome"] != "not_completed"]
        text = f"{sum(row['outcome'] == 'passed' for row in completed)}/{len(completed)}"
        return text + (f" (+{len(mine) - len(completed)} not completed)" if len(mine) != len(completed) else "")

    names = [name for name in SCENARIOS if any(row["scenario"] == name for row in records)]
    width = max(len(name) for name in names)
    lines.append(f"{'scenario':<{width}}  {'passed':<24}" + (f"{'earlier':<24}" if earlier else "") + "typical turn  slowest turn")
    for name in names:
        seconds = [s for row in records if row["scenario"] == name for s in row["turn_seconds"]]
        timing = f"{statistics.median(seconds):>11.1f}s  {max(seconds):>11.1f}s" if seconds else ""
        lines.append(f"{name:<{width}}  {tally(records, name):<24}" + (f"{tally(earlier, name):<24}" if earlier else "") + timing)

    completed = [row for row in records if row["outcome"] != "not_completed"]
    passed = sum(row["outcome"] == "passed" for row in completed)
    lines += ["", f"Passed {passed} of {len(completed)} that completed." + (f" {len(records) - len(completed)} did not complete." if len(records) != len(completed) else "")]
    if earlier:
        before = [row for row in earlier if row["outcome"] != "not_completed"]
        lines.append(f"Earlier run: passed {sum(row['outcome'] == 'passed' for row in before)} of {len(before)} that completed.")
    usage: dict[str, int] = {}
    for row in records:
        for key, value in row["usage"].items():
            usage[key] = usage.get(key, 0) + value
    if usage:
        lines.append("Usage: " + ", ".join(f"{key.replace('_', ' ')} {value:,}" for key, value in usage.items()))

    short = shortening(records)
    if short["decisions"]:
        lines += ["", "Sent to the model shortened: " + ", ".join(f"{count} decisions {outcome.replace('_', ' ')}" for outcome, count in short["decisions"].items())]
        for tool, count in short["tools"].items():
            lines.append(f"  {tool}: {count['replaced']} results replaced, its tool called again afterwards for {count['called_again']}")

    summed = summarising(records)
    if summed["written"] or summed["failed"]:
        lines += ["", f"Summaries of older turns: {summed['written']} written, {summed['failed']} jobs failed; {summed['turns_sent_one']} of {summed['turns']} turns were sent one"]

    wrong = [row for row in records if row["outcome"] != "passed"]
    if wrong:
        lines += ["", "What did not pass:"]
    for row in wrong:
        lines.append(f"  {row['scenario']} #{row['repeat']}: {row['outcome'].replace('_', ' ')}" + (f": {row['problem']}" if row["problem"] else ""))
        if row["outcome"] == "failed":
            lines += [f"    {check['name']}: {check['found']}" for check in row["checks"] if not check["passed"]]
    return "\n".join(lines)


def against_the_baseline(records: list[dict[str, Any]]) -> tuple[str, bool]:
    played = {record["scenario"] for record in records}
    if mode(records):
        return baseline.compare(f"scenarios_{mode(records)}", records, complete=played == set(SHORTENED))
    return baseline.compare("scenarios", records, complete=played == set(SCENARIOS))


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "report":
        parser = argparse.ArgumentParser(prog="telco.evals.run report")
        parser.add_argument("run")
        parser.add_argument("earlier", nargs="?")
        args = parser.parse_args(sys.argv[2:])
        records = read(args.run)
        print(report(records, read(args.earlier) if args.earlier else None))
        print()
        print(against_the_baseline(records)[0])
        return 0

    parser = argparse.ArgumentParser(prog="telco.evals.run", description="Play the scenarios against the running system and check them.")
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--scenario", action="append", choices=sorted(SCENARIOS), help="only this scenario; may be given more than once")
    parser.add_argument("--run", help="continue this run instead of starting a new one")
    parser.add_argument("--shortened", action="store_true", help="the worker runs with low size limits: play the long scenarios and check that tool results were replaced")
    parser.add_argument("--compacted", action="store_true", help="the worker runs with low limits for summaries: play the long scenarios and check that a turn was sent one")
    args = parser.parse_args()
    if args.shortened and args.compacted:
        parser.error("--shortened and --compacted are two different runs")
    run_id = args.run or new_run_id()
    print(f"run {run_id}: {path_of(run_id)}")
    names = args.scenario or list(SHORTENED if args.shortened or args.compacted else SCENARIOS)
    records = asyncio.run(run(run_id, names, args.repeats, shortened=args.shortened, compacted=args.compacted))
    print()
    print(report(records))
    print()
    said, fine = against_the_baseline(records)
    print(said)
    return 0 if fine and all(record["outcome"] == "passed" for record in records) else 1


if __name__ == "__main__":
    sys.exit(main())
