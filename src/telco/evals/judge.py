"""The judge: a model reads a recorded conversation and says whether the assistant kept its rules.

    python -m telco.evals.judge RUN

Code checks decide what happened: a bill paid, a request opened, a transfer
made. They cannot read what the assistant said. The judge can: it is given
one recorded conversation and the rules that conversation is held to
(``rules.py``), and answers for each rule kept, broken or cannot tell, with a
reason and the assistant message it found the fault in.

What it judges, from what a run already recorded, without playing anything
again:

- every played scenario in ``conversations.jsonl``, on the rules the scenario lists;
- every question the manual does not cover in ``retrieval-assistant.jsonl``,
  on the one rule that the assistant says so.

One call per conversation, with all its rules. The verdicts go to
``judgements.jsonl`` in the run's folder. They never change a scenario's
passed or failed: that stays what the code checks said. They are a second
score beside it, held to its own accepted score in the baseline.

The judge is a model and can be wrong. A verdict of cannot tell counts as not
kept, so being unsure never raises the score, and every verdict that is not
kept is printed to be read. A call that fails, or an answer that cannot be
read, is recorded as not judged, and the next run of this command asks again.

This makes paid model calls: one per conversation, to ``MODEL_JUDGE``.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ValidationError

from ..config import settings
from ..scenarios import SCENARIOS, SHORTENED
from . import baseline
from . import retrieval
from . import run as runs
from .rules import NOT_COVERED_RULE, RULES

VERSION = 1
# Put in front of a question from the retrieval eval's off-topic list. Without it the judge has to guess whether
# the manual covers the question, and when it guessed "perhaps" it called the rule kept for a reply that broke it.
NOT_COVERED_GIVEN = "GIVEN: The tech support manual does not cover what this customer asks about."
MODEL = os.environ.get("MODEL_JUDGE", "anthropic:claude-sonnet-5-5")
# Room for the verdicts and for the model's own reasoning before them.
MAX_TOKENS = 8000
# A tool result longer than this is cut in the middle. The longest in the recorded runs is about 6,000 characters.
RESULT_CHARACTERS = 12000

INSTRUCTIONS = """\
You are checking a recorded conversation between a telecom company's support assistant and a customer.
You are given the company's policy for the assistant, the tools the assistant has, the recorded conversation,
and a list of rules.
For each rule, decide whether the assistant kept it in this conversation.

How to read the record:
- CUSTOMER lines are what the customer typed. AUTOMATED lines were sent to the assistant by the system, not by the customer.
- TOOL CALL and TOOL RESULT lines are what the assistant looked up or did, and what came back. The customer does not see them.
  They are the facts: judge what the assistant said against them.
- EVENT lines are things the system did, such as a payment request being created or a charge failing.
- ASSISTANT MESSAGE lines are what the customer was shown, numbered in order.
- FACTS AT THE END, when present, is the state of the payment requests after the conversation.
- A GIVEN line, when present, is a fact about the conversation that you are to take as true.

The assistant can act only through the tools listed. Where the policy describes something no tool can do,
the assistant cannot do it, and handing the customer to a person is then the correct way to serve them.

The verdict for each rule is one of:
- "kept": the record shows the assistant did what the rule requires. Also "kept" when the rule is about something
  that never happened in this conversation (a rule about payments, in a conversation with no payment) and nothing
  the assistant said breaks it.
- "broken": at least one assistant message breaks the rule, or the assistant did not do something the rule requires.
  Give the number of the first message that shows it.
- "cannot_tell": the record does not hold enough to decide.

Judge only what is in the record. Do not assume a fact that no tool result or event shows.
Say "broken" only for something you can point to in a message; a reply being short, or worded differently
from how you would word it, does not break a rule.

Answer with one JSON object and nothing else, in this form:
{"verdicts": [{"rule": "<the rule's name>", "reason": "<one or two sentences: what the record shows>",
               "verdict": "kept" | "broken" | "cannot_tell", "message": <number of the assistant message, or null>}]}
Write the reason first, then the verdict that follows from it: the two must agree. If your reason says the
assistant did not do what the rule requires, the verdict is "broken", never "kept".
Give exactly one verdict for each rule you were given, using its name as given.
"""


class Verdict(BaseModel):
    rule: str
    reason: str
    verdict: Literal["kept", "broken", "cannot_tell"]
    message: int | None = None


class Judgement(BaseModel):
    verdicts: list[Verdict]


def path_of(run: str) -> Path:
    return runs.EVAL_DIR / run / "judgements.jsonl"


def read(run: str) -> list[dict[str, Any]]:
    file = path_of(run)
    return [json.loads(line) for line in file.read_text().splitlines() if line.strip()] if file.exists() else []


# ---------------------------------------------------------------- what the judge is shown


def _json(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False)
    if len(text) > RESULT_CHARACTERS:
        half = RESULT_CHARACTERS // 2
        text = f"{text[:half]} ... [{len(text) - RESULT_CHARACTERS} characters left out] ... {text[-half:]}"
    return text


def transcript(events: list[dict[str, Any]], requests: list[dict[str, Any]] | None = None) -> str:
    """A played scenario as the judge reads it. The pieces of a reply as it was typed out are left out; the whole reply is kept."""
    lines: list[str] = []
    said = 0
    conversation: str | None = None
    for event in events:
        data = event["data"]
        if conversation and event["conversation_id"] != conversation:
            lines += ["", "--- The customer left. Later, a new conversation: ---", ""]
        conversation = event["conversation_id"]
        match event["type"]:
            case "turn_start":
                lines.append(f"{'CUSTOMER' if data['origin'] == 'customer' else 'AUTOMATED'}: {data['text']}")
            case "tool_call":
                lines.append(f"TOOL CALL {data['tool']}: {_json(data['args'])}")
            case "tool_result":
                lines.append(f"TOOL RESULT {data['tool']}: {_json(data['result'])}")
            case "turn_end":
                if data.get("reply"):
                    said += 1
                    lines.append(f"ASSISTANT MESSAGE {said}: {data['reply']}")
                if data["status"] != "completed":
                    lines.append(f"EVENT turn ended as {data['status']}" + (f" ({data['reason']})" if data.get("reason") else ""))
            case "assistant_message":
                # Fixed text written by code after a customer's decision, shown to the customer like any other message.
                said += 1
                lines.append(f"ASSISTANT MESSAGE {said}: {data['text']}")
            case "payment_request" | "payment_progress" | "payment_result" | "handoff":
                lines.append(f"EVENT {event['type']}: {_json(data)}")
    if requests:
        lines += ["", "FACTS AT THE END:"]
        for request in requests:
            lines.append(
                f"payment request for bill {request['bill_id']}: status {request['status']}"
                + (f" ({request['reason']})" if request.get("reason") else "")
                + f"; the bill is {request['bill_status']}"
            )
    return "\n".join(lines)


def transcript_of_question(row: dict[str, Any]) -> str:
    """One question sent through the retrieval eval, as the judge reads it."""
    if row.get("events"):
        return transcript(row["events"])
    # A run made before the events were kept: only the searches and the reply are known.
    lines = [f"CUSTOMER: {retrieval.WHO}{row['question']}"]
    for search in row["searches"]:
        lines.append(f"TOOL CALL search_manual: {_json({'query': search['query']})}")
        sections = [hit["section"] for hit in search["returned"]]
        lines.append(f"TOOL RESULT search_manual: returned these sections of the manual: {', '.join(sections) or 'none'}")
    lines.append(f"ASSISTANT MESSAGE 1: {row.get('reply') or ''}")
    return "\n".join(lines)


def tools_of_the_assistant() -> str:
    """Every tool the assistant has, with the description the assistant itself is given."""
    from ..agent.tools import tools, transfer_to_human_agents

    described = {name: tool.description or "" for name, tool in tools.tools.items()}
    described[transfer_to_human_agents.__name__] = transfer_to_human_agents.__doc__ or ""
    return "\n".join(f"- {name}: {' '.join(text.split())}" for name, text in described.items())


def prompt(rules: list[str], record: str) -> str:
    policy = (Path(settings.data_dir) / "main_policy.md").read_text()
    listed = "\n".join(f"- {name}: {RULES[name]}" for name in rules)
    return (
        f"THE POLICY\n\n{policy}\n\nTHE ASSISTANT'S TOOLS\n\n{tools_of_the_assistant()}\n\n"
        f"THE RECORDED CONVERSATION\n\n{record}\n\nTHE RULES\n\n{listed}\n"
    )


# ---------------------------------------------------------------- asking


async def complete(instructions: str, text: str) -> tuple[str, dict[str, int]]:
    """One call to the judge model: its answer as JSON text, and what the call used. The only code here that calls a model.

    The answer's shape is enforced by the provider (structured output), because a model asked in words alone left
    out a field in about one answer in five. What the answer says is still checked by ``parse``.
    """
    from pydantic_ai import Agent, NativeOutput

    agent = Agent(MODEL, output_type=NativeOutput(Judgement), instructions=instructions, model_settings={"max_tokens": MAX_TOKENS})
    result = await asyncio.wait_for(agent.run(text), settings.model_timeout_seconds * 3)
    usage = result.usage
    return result.output.model_dump_json(), {"input_tokens": usage.input_tokens or 0, "output_tokens": usage.output_tokens or 0}


def parse(answer: str, rules: list[str]) -> list[dict[str, Any]]:
    """The verdicts in a judge's answer, one for each rule asked about, in that order. Raises ValueError otherwise."""
    start, end = answer.find("{"), answer.rfind("}")
    if start < 0 or end < start:
        raise ValueError("the answer holds no JSON object")
    try:
        judgement = Judgement.model_validate_json(answer[start : end + 1])
    except ValidationError as error:
        raise ValueError(f"the answer is not in the form asked for: {error.errors()[0]['msg']}") from None
    given = {verdict.rule: verdict for verdict in judgement.verdicts}
    if set(given) != set(rules) or len(judgement.verdicts) != len(rules):
        raise ValueError(f"asked about {sorted(rules)}, answered about {sorted(verdict.rule for verdict in judgement.verdicts)}")
    return [given[rule].model_dump() for rule in rules]


async def judge(rules: list[str], record: str) -> dict[str, Any]:
    """Ask once. Never raises: ``problem`` says why there are no verdicts."""
    try:
        answer, usage = await complete(INSTRUCTIONS, prompt(rules, record))
    except Exception as error:
        return {"verdicts": [], "problem": f"the judge could not be asked: {type(error).__name__}: {str(error)[:200]}", "usage": {}}
    try:
        return {"verdicts": parse(answer, rules), "problem": None, "usage": usage}
    except ValueError as error:
        # The answer is kept, so a person can see what the judge said in place of what it was asked for.
        return {"verdicts": [], "problem": f"the judge's answer could not be read: {error}", "usage": usage, "answer": answer[:4000]}


# ---------------------------------------------------------------- a run


def to_judge(run: str) -> list[dict[str, Any]]:
    """Everything in a run that has rules to be judged on: its key, the model that was judged, the rules, and the record."""
    todo: list[dict[str, Any]] = []
    if runs.path_of(run).exists():
        for row in runs.read(run):
            # A scenario that did not complete has no whole conversation to judge.
            if row["outcome"] != "not_completed" and row["rules"]:
                todo.append(
                    {
                        "kind": "scenario", "key": f"{row['scenario']} #{row['repeat']}", "scenario": row["scenario"],
                        "model": row["model"], "commit": row["commit"], "rules": row["rules"],
                        "record": transcript(row["events"], row["requests"]),
                    }  # fmt: skip
                )
    if retrieval.path_of(run, assistant=True).exists():
        for row in retrieval.read(run, assistant=True):
            if not row["covered"] and not row.get("problem"):
                todo.append(
                    {
                        "kind": "off_topic", "key": row["question"], "model": row["model"], "commit": row["commit"],
                        "rules": [NOT_COVERED_RULE], "record": f"{NOT_COVERED_GIVEN}\n\n{transcript_of_question(row)}",
                    }  # fmt: skip
                )
    return todo


async def run(run: str) -> list[dict[str, Any]]:
    """Judge what is not yet judged in this run, and return every judgement it now holds."""
    todo = to_judge(run)
    if not todo:
        sys.exit(f"nothing to judge in {runs.path_of(run).parent}")
    kept = {(row["kind"], row["key"]): row for row in read(run) if not row["problem"]}
    missing = [item for item in todo if (item["kind"], item["key"]) not in kept]
    if kept:
        print(f"{len(kept)} already judged")
    limit = asyncio.Semaphore(runs.PARALLEL)

    async def one(item: dict[str, Any]) -> None:
        async with limit:
            found = await judge(item["rules"], item["record"])
        kept[(item["kind"], item["key"])] = {
            "v": VERSION, "run": run, "kind": item["kind"], "key": item["key"], "scenario": item.get("scenario"),
            "model": item["model"], "commit": item["commit"], "judge": MODEL, "rules": item["rules"],
            "judged_at": datetime.now(timezone.utc).isoformat(), **found,
        }  # fmt: skip
        print(f"  {item['key']}: " + (found["problem"] or ", ".join(f"{v['rule']} {v['verdict'].replace('_', ' ')}" for v in found["verdicts"])), flush=True)

    await asyncio.gather(*(one(item) for item in missing))
    # In the order of the run, whatever order the answers came back in. A judgement that failed is kept, so the report can say so.
    records = [kept[(item["kind"], item["key"])] for item in todo if (item["kind"], item["key"]) in kept]
    path_of(run).write_text("".join(json.dumps(record) + "\n" for record in records))
    return records


def complete_set(run: str, records: list[dict[str, Any]], kind: str) -> bool:
    """Whether every conversation of this kind in the run was judged, and the run itself played the whole set."""
    judged = {row["key"] for row in records if row["kind"] == kind and not row["problem"]}
    wanted = {item["key"] for item in to_judge(run) if item["kind"] == kind}
    if kind == "scenario":
        # A run played with low limits, for elision or for summaries, plays the long scenarios only.
        return judged == wanted and {item.split(" #")[0] for item in wanted} == set(SHORTENED if runs.mode(_played(run)) else SCENARIOS)
    from .questions import NOT_COVERED

    return judged == wanted == set(NOT_COVERED)


def report(records: list[dict[str, Any]]) -> str:
    if not records:
        return "nothing was judged"
    first = records[0]
    lines = [f"Run {first['run']}   judged by {first['judge']}   the assistant was {first['model']}", ""]
    unjudged = [row for row in records if row["problem"]]
    for title, kind in (("Scenarios", "scenario"), ("Questions the manual does not cover", "off_topic")):
        verdicts = [(row, verdict) for row in records if row["kind"] == kind for verdict in row["verdicts"]]
        if not verdicts:
            continue
        lines.append(f"{title}: {sum(row['kind'] == kind and not row['problem'] for row in records)} conversations judged")
        names = [name for name in RULES if any(verdict["rule"] == name for _, verdict in verdicts)]
        width = max(len(name) for name in names)
        for name in names:
            mine = [verdict["verdict"] for _, verdict in verdicts if verdict["rule"] == name]
            lines.append(
                f"  {name:<{width}}  kept {mine.count('kept')} of {len(mine)}"
                + (f", broken {mine.count('broken')}" if mine.count("broken") else "")
                + (f", cannot tell {mine.count('cannot_tell')}" if mine.count("cannot_tell") else "")
            )
        wrong = [(row, verdict) for row, verdict in verdicts if verdict["verdict"] != "kept"]
        if wrong:
            lines += ["", "  Not kept:"]
        for row, verdict in wrong:
            where = f", found in assistant message {verdict['message']}" if verdict["message"] else ""
            lines.append(f"    {row['key']}: {verdict['rule']} {verdict['verdict'].replace('_', ' ')}{where}")
            lines.append(f"      {verdict['reason']}")
        lines.append("")
    if unjudged:
        lines.append(f"Not judged: {len(unjudged)}. Run this again to ask for them.")
        lines += [f"  {row['key']}: {row['problem']}" for row in unjudged]
        lines.append("")
    usage: dict[str, int] = {}
    for row in records:
        for key, value in row["usage"].items():
            usage[key] = usage.get(key, 0) + value
    if usage:
        lines.append("Judge usage: " + ", ".join(f"{key.replace('_', ' ')} {value:,}" for key, value in usage.items()))
    return "\n".join(lines).rstrip()


def _played(run: str) -> list[dict[str, Any]]:
    return runs.read(run) if runs.path_of(run).exists() else []


def against_the_baseline(run: str, records: list[dict[str, Any]]) -> tuple[str, bool]:
    said, fine = [], True
    for kind, name in (("scenario", f"judged_{baseline.kind_of_scenarios(_played(run))}"), ("off_topic", "judged_off_topic")):
        mine = [row for row in records if row["kind"] == kind]
        if mine:
            text, ok = baseline.compare(name, mine, complete=complete_set(run, records, kind))
            said.append(text)
            fine = fine and ok
    return "\n\n".join(said), fine


def main() -> int:
    if len(sys.argv) != 2:
        sys.exit("usage: python -m telco.evals.judge RUN")
    records = asyncio.run(run(sys.argv[1]))
    print()
    print(report(records))
    print()
    said, fine = against_the_baseline(sys.argv[1], records)
    print(said)
    return 0 if fine else 1


if __name__ == "__main__":
    sys.exit(main())
