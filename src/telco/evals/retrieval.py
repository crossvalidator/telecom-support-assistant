"""Measure the search: ask it the questions in ``questions.py`` and see what it returns.

    python -m telco.evals.retrieval
    python -m telco.evals.retrieval --assistant [--limit N] [--run ID]
    python -m telco.evals.retrieval report RUN

For each question, the measure is whether a section that answers it is among
the sections the search returns to the assistant (the first
``SEARCH_TOP_K``), and at which place. For each question the manual does not
cover, the measure is whether the search returns nothing.

There are two ways to ask.

1. Straight to the search, with the question as written. No model is asked
   anything and no data is changed: the search runs in this process against
   the ingested manual. One line per question goes to
   ``EVAL_DIR/<run>/retrieval.jsonl``.
2. ``--assistant``: each question is sent to the running system as the first
   message of a new conversation, as a customer would send it. The assistant
   decides whether to search and writes the search text itself. What is
   measured is the searches it made. With a real model set this costs money.
   One line per question goes to ``EVAL_DIR/<run>/retrieval-assistant.jsonl``;
   a stopped run continues with ``--run ID``. The conversations stay in the
   system until `make reset`.

Neither changes anything in the search. A person reads the misses and decides.
A run ends by comparing itself with the accepted scores (``baseline.py``) and
exits with an error if it is below them.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import sys
import time
from pathlib import Path
from typing import Any

import httpx

from .. import db
from ..config import settings
from ..knowledge import retrieval
from . import baseline
from . import run as runs
from .player import NotCompleted, Player
from .questions import NOT_COVERED, QUESTIONS, Question

VERSION = 1
# The assistant identifies the customer before it helps, so each question arrives with a customer ID in front.
WHO = "I'm customer C1001. "


def path_of(run: str, assistant: bool = False) -> Path:
    return runs.EVAL_DIR / run / ("retrieval-assistant.jsonl" if assistant else "retrieval.jsonl")


def read(run: str, assistant: bool = False) -> list[dict[str, Any]]:
    file = path_of(run, assistant)
    if not file.exists():
        sys.exit(f"no such run: {file}")
    return [json.loads(line) for line in file.read_text().splitlines() if line.strip()]


def _hits(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "section": hit["url"].rsplit("#", 1)[1],
            "ref": hit["ref"],
            "full_text_rank": hit.get("full_text_rank"),
            "dense_similarity": hit.get("dense_similarity"),
            "rerank_score": hit.get("rerank_score"),
        }
        for hit in results
    ]


def record(run: str, text: str, question: Question | None, searches: list[dict[str, Any]], **more: Any) -> dict[str, Any]:
    """One question and the searches made for it. ``question`` is None for a question the manual does not cover.

    Each search is ``{"query": ..., "returned": [...]}``. With several, the
    question counts as found at the best place any one of them gave it.
    """

    def place(accepted: tuple[str, ...], search: dict[str, Any]) -> int | None:
        return next((n for n, hit in enumerate(search["returned"], start=1) if hit["section"] in accepted), None)

    def best(accepted: tuple[str, ...]) -> tuple[int | None, dict[str, Any] | None]:
        placed = [(place(accepted, search), search) for search in searches]
        return min(((n, search) for n, search in placed if n), key=lambda pair: pair[0], default=(None, None))

    found, by = best(question.accepted) if question else (None, None)
    shown = by or next((search for search in searches if search["returned"]), None)
    return {
        "v": VERSION,
        "run": run,
        "commit": os.environ.get("EVAL_COMMIT") or None,
        "question": text,
        "covered": question is not None,
        "source": question.source if question else None,
        "accepted": list(question.accepted) if question else [],
        # The place of the first returned section that answers the question, and of the section it was written from.
        "place": found,
        "source_place": best((question.source,))[0] if question else None,
        "searches": searches,
        # The search that found it; or, when none did, the first that returned anything.
        "returned": shown["returned"] if shown else [],
        "top_k": settings.search_top_k,
        **more,
    }


async def ask(run: str, text: str, question: Question | None) -> dict[str, Any]:
    """Search once. ``question`` is None for a question the manual does not cover."""
    started = time.perf_counter()
    found = await retrieval.search(text)
    seconds = round(time.perf_counter() - started, 3)
    return record(
        run, text, question, [{"query": text, "returned": _hits(found["results"])}],
        through="search", dense=found["dense"], reranked=found["reranked"], seconds=seconds,
    )


async def ask_assistant(api: httpx.AsyncClient, run: str, text: str, question: Question | None) -> dict[str, Any]:
    """Send the question to the assistant as a customer's first message, and record the searches it made. Never raises."""
    player = Player(api, runs.STEP_SECONDS)
    problem: str | None = None
    try:
        await player.start()
        await player.say(WHO + text)
    except NotCompleted as stopped:
        problem = str(stopped)
    except httpx.HTTPError as error:
        problem = f"the API could not be reached: {type(error).__name__}"
    try:
        turns = (await player.played()).turns
    except (httpx.HTTPError, ValueError, IndexError) as error:
        problem = problem or f"what was recorded could not be read: {type(error).__name__}"
        turns = []
    if problem is None and any(turn["status"] != "completed" for turn in turns):
        problem = f"the turn ended as {turns[0]['status']}: {turns[0]['reason']}"

    # The events are in order, so the n-th result of the search tool belongs to its n-th call.
    asked = [e["data"]["args"].get("query", "") for e in player.events if e["type"] == "tool_call" and e["data"]["tool"] == "search_manual"]
    answers = [e["data"]["result"] for e in player.events if e["type"] == "tool_result" and e["data"]["tool"] == "search_manual"]
    searches = [
        {"query": query, "returned": _hits(result.get("results", []) if isinstance(result, dict) else [])}
        for query, result in zip(asked, answers)
    ]
    usage: dict[str, int] = {}
    for turn in turns:
        for key, value in (turn["usage"] or {}).items():
            usage[key] = usage.get(key, 0) + (value or 0)
    return record(
        run, text, question, searches,
        through="assistant", dense=True, problem=problem, model=next((turn["model"] for turn in turns if turn["model"]), None),
        usage=usage, reply=turns[0]["reply"] if turns else None, conversation_id=player.conversation_ids[0] if player.conversation_ids else None,
        # Everything that happened, for the judge. The pieces of the reply as it was typed are left out.
        events=[event for event in player.events if event["type"] != "model_text"],
    )  # fmt: skip


def chosen(limit: int | None) -> list[tuple[str, Question | None]]:
    """Every question, or ``limit`` of them spread evenly through the list, for a trial."""
    everything: list[tuple[str, Question | None]] = [(question.text, question) for question in QUESTIONS] + [(text, None) for text in NOT_COVERED]
    if not limit or limit >= len(everything):
        return everything
    return [everything[round(n * (len(everything) - 1) / max(limit - 1, 1))] for n in range(limit)]


async def run_assistant(run: str, limit: int | None = None, api_url: str = settings.api_url) -> list[dict[str, Any]]:
    file = path_of(run, assistant=True)
    file.parent.mkdir(parents=True, exist_ok=True)
    done = {row["question"] for row in read(run, assistant=True)} if file.exists() else set()
    if done:
        print(f"continuing run {run}: {len(done)} already asked")
    todo = [(text, question) for text, question in chosen(limit) if text not in done]
    several = asyncio.Semaphore(runs.PARALLEL)
    asked: list[str] = []
    async with httpx.AsyncClient(base_url=api_url, timeout=30) as api:
        try:
            await api.get("/health")
        except httpx.TransportError:
            sys.exit("The assistant is not running. Start it with: make up")

        async def one(text: str, question: Question | None) -> None:
            async with several:
                row = await ask_assistant(api, run, text, question)
            with file.open("a") as out:
                out.write(json.dumps(row) + "\n")
            asked.append(text)
            print(f"  asked {len(done) + len(asked)} of {len(done) + len(todo)}", end="\r", flush=True)

        await asyncio.gather(*(one(text, question) for text, question in todo))
    print()
    return read(run, assistant=True)


async def run(run: str) -> list[dict[str, Any]]:
    file = path_of(run)
    file.parent.mkdir(parents=True, exist_ok=True)
    try:
        if not await db.query("SELECT 1 FROM support.doc_chunks LIMIT 1"):
            sys.exit("The manual has not been ingested. Run: make up")
        await retrieval.search("warm up")  # the first search of a process reads the model files; it is not timed
        records = [await ask(run, question.text, question) for question in QUESTIONS]
        records += [await ask(run, text, None) for text in NOT_COVERED]
    finally:
        await db.close()
    file.write_text("".join(json.dumps(record) + "\n" for record in records))
    return records


def report(records: list[dict[str, Any]]) -> str:
    if not records:
        return "nothing was asked"
    first = records[0]
    covered = [row for row in records if row["covered"]]
    others = [row for row in records if not row["covered"]]
    assistant = first.get("through") == "assistant"
    how = f"asked through the assistant ({first.get('model')})" if assistant else "asked straight to the search"
    lines = [f"Run {first['run']}   commit {first['commit'] or 'unknown'}   {how}   the search returns {first['top_k']} sections", ""]
    unfinished = [row for row in records if row.get("problem")]
    if unfinished:
        lines += [f"{len(unfinished)} could not be asked or did not finish, and are left out: {unfinished[0]['problem']}", ""]
        records = [row for row in records if not row.get("problem")]
        covered = [row for row in records if row["covered"]]
        others = [row for row in records if not row["covered"]]

    def searched(row: dict[str, Any]) -> list[str]:
        return [f'    searched "{search["query"]}": {", ".join(hit["section"] for hit in search["returned"]) or "nothing"}' for search in row["searches"]]
    if not all(row["dense"] for row in records):
        lines += ["The embedding ranking was not used for every question: these figures are for full-text search alone.", ""]
    # Runs made before the reranker, and runs through the assistant, do not record this.
    unranked = [row for row in records if row.get("reranked") is False and row["returned"]]
    if unranked:
        lines += [f"The reranker was not used for {len(unranked)} of {len(records)} questions: those kept the merged order.", ""]

    if covered:
        found = [row for row in covered if row["place"]]
        lines.append(f"Questions the manual answers: {len(covered)}")
        if assistant:
            lines.append(f"  the assistant searched:                   {sum(bool(row['searches']) for row in covered)} of {len(covered)}")
        lines.append(f"  a section that answers it was returned:   {len(found)} of {len(covered)}")
        lines.append(f"  ... and was the first one returned:       {sum(row['place'] == 1 for row in covered)} of {len(covered)}")
        lines.append(f"  the section it was written from returned: {sum(bool(row['source_place']) for row in covered)} of {len(covered)}")
        # Mean reciprocal rank: 1 for first place, 1/2 for second, 0 for not returned, averaged.
        lines.append(f"  average of 1/place (1.0 is always first):  {sum(1 / row['place'] for row in found) / len(covered):.2f}")
        missed = [row for row in covered if not row["place"]]
        if missed:
            lines += ["", "Not found:"]
        for row in missed:
            lines.append(f'  "{row["question"]}"')
            lines.append(f"    answered by: {', '.join(row['accepted'])}")
            if assistant:
                lines += searched(row) or ["    the assistant did not search"]
            else:
                lines.append(f"    returned:    {', '.join(hit['section'] for hit in row['returned']) or 'nothing'}")

    if others:
        nothing = [row for row in others if not row["returned"]]
        lines += ["", f"Questions the manual does not cover: {len(others)}"]
        if assistant:
            lines.append(f"  the assistant did not search: {sum(not row['searches'] for row in others)} of {len(others)}")
            lines.append(f"  it searched and was given nothing: {sum(bool(row['searches']) and not row['returned'] for row in others)} of {len(others)}")
            lines.append(f"  it searched and was given sections: {len(others) - len(nothing)} of {len(others)}")
        else:
            lines.append(f"  returned nothing: {len(nothing)} of {len(others)}")
        wrong = [row for row in others if row["returned"]]
        if wrong:
            lines += ["", "Returned something:"]
        for row in wrong:
            top = row["returned"][0]
            why = "shares a word" if any(hit["full_text_rank"] for hit in row["returned"]) else "close in meaning"
            lines.append(f'  "{row["question"]}"')
            if assistant:
                lines += searched(row)
            else:
                lines.append(f"    first returned: {top['section']} ({why}; similarity {top['dense_similarity']})")
    times = sorted(row["seconds"] for row in records if row.get("seconds") is not None)
    if times:
        lines += ["", f"Search time: typical {statistics.median(times) * 1000:.0f} ms, slowest tenth from {times[len(times) * 9 // 10] * 1000:.0f} ms, slowest {times[-1] * 1000:.0f} ms"]
    usage: dict[str, int] = {}
    for row in records:
        for key, value in (row.get("usage") or {}).items():
            usage[key] = usage.get(key, 0) + value
    if usage:
        lines += ["", "Usage: " + ", ".join(f"{key.replace('_', ' ')} {value:,}" for key, value in usage.items())]
    return "\n".join(lines)


def changes(records: list[dict[str, Any]], earlier: list[dict[str, Any]]) -> str:
    """Which questions were answered differently from an earlier run: the ones a total hides."""
    before = {row["question"]: row for row in earlier if not row.get("problem")}
    pairs = [(before[row["question"]], row) for row in records if not row.get("problem") and row["question"] in before]
    covered = [(was, now) for was, now in pairs if now["covered"]]

    def place(row: dict[str, Any]) -> str:
        return f"place {row['place']}" if row["place"] else ("not found" if row.get("searches", True) else "not searched for")  # the first runs kept no list of searches

    groups = {
        "Found now, not before": [(was, now) for was, now in covered if now["place"] and not was["place"]],
        "Found before, not now": [(was, now) for was, now in covered if was["place"] and not now["place"]],
        "Off-topic, given nothing before and sections now": [(was, now) for was, now in pairs if not now["covered"] and now["returned"] and not was["returned"]],
        "Off-topic, given sections before and nothing now": [(was, now) for was, now in pairs if not now["covered"] and was["returned"] and not now["returned"]],
    }
    both = [(was, now) for was, now in covered if was["place"] and now["place"]]
    lines = [
        f"Against run {earlier[0]['run']}, question by question ({len(pairs)} asked in both):",
        f"  found in both: {len(both)}, of which {sum(now['place'] < was['place'] for was, now in both)} moved up "
        f"and {sum(now['place'] > was['place'] for was, now in both)} moved down",
    ]
    for title, rows in groups.items():
        if rows:
            lines.append(f"  {title}: {len(rows)}")
            lines += [f'    "{now["question"]}" ({place(was)}, now {place(now)})' if now["covered"] else f'    "{now["question"]}"' for was, now in rows]
    return "\n".join(lines)


def against_the_baseline(records: list[dict[str, Any]]) -> tuple[str, bool]:
    """The comparison of scores, then, when the baseline's run is still on this machine, the questions that changed."""
    assistant = bool(records) and records[0].get("through") == "assistant"
    kind = "retrieval_assistant" if assistant else "retrieval"
    whole = {row["question"] for row in records} == {question.text for question in QUESTIONS} | set(NOT_COVERED)
    said, fine = baseline.compare(kind, records, complete=whole)
    good = baseline.load().get(kind, {}).get("run")
    if records and good and good != records[0]["run"] and path_of(good, assistant).exists():
        said += "\n\n" + changes(records, read(good, assistant))
    return said, fine


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "report":
        if len(sys.argv) != 3:
            sys.exit("usage: python -m telco.evals.retrieval report RUN")
        found = [read(sys.argv[2], assistant) for assistant in (False, True) if path_of(sys.argv[2], assistant).exists()]
        if not found:
            sys.exit(f"no such run: {path_of(sys.argv[2]).parent}")
        print("\n\n".join(report(records) + "\n\n" + against_the_baseline(records)[0] for records in found))
        return 0
    parser = argparse.ArgumentParser(prog="telco.evals.retrieval", description="Ask the search the written questions and report what it returned.")
    parser.add_argument("--assistant", action="store_true", help="send each question to the running assistant and measure the searches it makes")
    parser.add_argument("--limit", type=int, help="with --assistant: ask only this many, spread through the list")
    parser.add_argument("--run", help="with --assistant: continue this run")
    args = parser.parse_args()
    run_id = args.run or runs.new_run_id()
    print(f"run {run_id}: {path_of(run_id, args.assistant)}")
    print()
    records = asyncio.run(run_assistant(run_id, args.limit) if args.assistant else run(run_id))
    print(report(records))
    print()
    said, fine = against_the_baseline(records)
    print(said)
    return 0 if fine else 1


if __name__ == "__main__":
    sys.exit(main())
