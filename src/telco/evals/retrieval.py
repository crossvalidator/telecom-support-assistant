"""Measure the search: ask it the questions in ``questions.py`` and see what it returns.

    python -m telco.evals.retrieval
    python -m telco.evals.retrieval report RUN

For each question, the measure is whether a section that answers it is among
the sections the search returns to the assistant (the first
``SEARCH_TOP_K``), and at which place. For each question the manual does not
cover, the measure is whether the search returns nothing.

No model is asked anything and no data is changed: the search runs in this
process against the ingested manual, with the local embedding model. It
writes one line per question to ``EVAL_DIR/<run>/retrieval.jsonl``, which is
not in git, and prints a report. It changes nothing in the search; a person
reads the misses and decides.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

from .. import db
from ..config import settings
from ..knowledge import retrieval
from . import run as runs
from .questions import NOT_COVERED, QUESTIONS, Question

VERSION = 1


def path_of(run: str) -> Path:
    return runs.EVAL_DIR / run / "retrieval.jsonl"


def read(run: str) -> list[dict[str, Any]]:
    file = path_of(run)
    if not file.exists():
        sys.exit(f"no such run: {file}")
    return [json.loads(line) for line in file.read_text().splitlines() if line.strip()]


async def ask(run: str, text: str, question: Question | None) -> dict[str, Any]:
    """Search once. ``question`` is None for a question the manual does not cover."""
    found = await retrieval.search(text)
    returned = [
        {
            "section": hit["url"].rsplit("#", 1)[1],
            "ref": hit["ref"],
            "full_text_rank": hit["full_text_rank"],
            "dense_similarity": hit["dense_similarity"],
        }
        for hit in found["results"]
    ]
    sections = [hit["section"] for hit in returned]

    def place(accepted: tuple[str, ...]) -> int | None:
        return next((n for n, section in enumerate(sections, start=1) if section in accepted), None)

    return {
        "v": VERSION,
        "run": run,
        "commit": os.environ.get("EVAL_COMMIT") or None,
        "question": text,
        "covered": question is not None,
        "source": question.source if question else None,
        "accepted": list(question.accepted) if question else [],
        # The place of the first returned section that answers the question, and of the section it was written from.
        "place": place(question.accepted) if question else None,
        "source_place": place((question.source,)) if question else None,
        "returned": returned,
        "dense": found["dense"],
        "top_k": settings.search_top_k,
    }


async def run(run: str) -> list[dict[str, Any]]:
    file = path_of(run)
    file.parent.mkdir(parents=True, exist_ok=True)
    try:
        if not await db.query("SELECT 1 FROM support.doc_chunks LIMIT 1"):
            sys.exit("The manual has not been ingested. Run: make up")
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
    lines = [f"Run {first['run']}   commit {first['commit'] or 'unknown'}   the search returns {first['top_k']} sections", ""]
    if not all(row["dense"] for row in records):
        lines += ["The embedding ranking was not used for every question: these figures are for full-text search alone.", ""]

    if covered:
        found = [row for row in covered if row["place"]]
        lines.append(f"Questions the manual answers: {len(covered)}")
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
            lines.append(f"    returned:    {', '.join(hit['section'] for hit in row['returned']) or 'nothing'}")

    if others:
        nothing = [row for row in others if not row["returned"]]
        lines += ["", f"Questions the manual does not cover: {len(others)}", f"  returned nothing: {len(nothing)} of {len(others)}"]
        wrong = [row for row in others if row["returned"]]
        if wrong:
            lines += ["", "Returned something:"]
        for row in wrong:
            top = row["returned"][0]
            why = "shares a word" if any(hit["full_text_rank"] for hit in row["returned"]) else "close in meaning"
            lines.append(f'  "{row["question"]}"')
            lines.append(f"    first returned: {top['section']} ({why}; similarity {top['dense_similarity']})")
    return "\n".join(lines)


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "report":
        if len(sys.argv) != 3:
            sys.exit("usage: python -m telco.evals.retrieval report RUN")
        print(report(read(sys.argv[2])))
        return 0
    run_id = runs.new_run_id()
    print(f"run {run_id}: {path_of(run_id)}")
    print()
    print(report(asyncio.run(run(run_id))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
