"""Checking the agent's instructions against the provider's policy.

Two checks, kept apart on purpose:

1. **Bookkeeping, by code** (``problems()``). ``docs/policy-mapping.md`` says
   where each line of the policy went. This checks that the mapping, the
   instructions and the policy file agree with each other. It runs in the
   tests and costs nothing.

2. **Meaning, by a judge model** (``scripts/judge_policy.py``). Bookkeeping
   cannot tell whether a rule still *means* the same. A model is shown only
   the policy and the instructions, never the mapping, and reports each
   policy rule as kept, changed or dropped, and each rule we added.
   ``compare()`` then holds its report against the mapping: a difference the
   mapping does not declare is a problem.

A judge is only worth trusting if it catches faults. ``planted()`` makes
copies of the instructions with one known fault each; the judge must find
every one before its verdict on the real instructions counts.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from ..config import settings
from . import instructions

ROOT = Path(__file__).resolve().parents[3]
MAPPING = ROOT / "docs" / "policy-mapping.md"
POLICY = Path(settings.data_dir) / "main_policy.md"

CARRIED_BY = {"instructions", "code", "replaced", "not in v1", "dropped", "context"}


# ---------------------------------------------------------------- the mapping file


@dataclass(frozen=True)
class Row:
    lines: frozenset[int]
    says: str
    carried_by: str
    how: str


def _table(text: str, heading: str) -> list[list[str]]:
    """The body rows of the markdown table under ``## heading``."""
    section = text.split(f"## {heading}", 1)[1].split("\n## ", 1)[0]
    rows = [line for line in section.splitlines() if line.startswith("|")]
    return [[cell.strip() for cell in row.strip("|").split("|")] for row in rows[2:]]


def _span(cell: str) -> frozenset[int]:
    first, _, last = cell.partition("-")
    return frozenset(range(int(first), int(last or first) + 1))


def rows(text: str | None = None) -> list[Row]:
    text = text if text is not None else MAPPING.read_text()
    return [Row(_span(cells[0]), cells[1], cells[2].strip("`"), cells[3]) for cells in _table(text, "Policy lines")]


def additions(text: str | None = None) -> dict[str, str]:
    text = text if text is not None else MAPPING.read_text()
    return {cells[0]: cells[1] for cells in _table(text, "Additions")}


def recorded_hash(text: str | None = None) -> str:
    text = text if text is not None else MAPPING.read_text()
    return re.search(r"Policy hash \(SHA-256\): `([0-9a-f]{64})`", text).group(1)


def policy_lines() -> dict[int, str]:
    """The policy's lines that say something, by line number (from 1)."""
    return {n: line for n, line in enumerate(POLICY.read_text().splitlines(), start=1) if line.strip()}


def problems(instructions_text: str | None = None, mapping_text: str | None = None) -> list[str]:
    """Everything on which the policy, the mapping and the instructions disagree. Empty means they agree."""
    found: list[str] = []
    mapped, listed, rules = rows(mapping_text), additions(mapping_text), instructions.rules(instructions_text)

    if hashlib.sha256(POLICY.read_bytes()).hexdigest() != recorded_hash(mapping_text):
        found.append("data/main_policy.md has changed since the mapping was written: review the mapping, then record the new hash")
    for row in mapped:
        if row.carried_by not in CARRIED_BY:
            found.append(f"lines {min(row.lines)}-{max(row.lines)}: unknown 'carried by' value {row.carried_by!r}")

    covered = set().union(*(row.lines for row in mapped))
    for number, line in policy_lines().items():
        if number not in covered:
            found.append(f"policy line {number} is in no row of the mapping: {line.strip()[:60]!r}")

    in_instructions = set().union(*(row.lines for row in mapped if row.carried_by == "instructions"))
    cited = set().union(*(rule.policy_lines for rule in rules))
    for rule in rules:
        if not rule.policy_lines and not rule.additions:
            found.append(f"instruction with no source: {rule.text[:60]!r}")
        for number in sorted(rule.policy_lines - in_instructions):
            found.append(f"instruction cites policy line {number}, which the mapping does not mark 'instructions': {rule.text[:60]!r}")
    for row in mapped:
        if row.carried_by == "instructions" and not row.lines & cited:
            found.append(f"mapping says lines {min(row.lines)}-{max(row.lines)} are in the instructions, but no instruction cites them")

    used = set().union(*(rule.additions for rule in rules))
    found += [f"addition {name} is used in the instructions but not listed in the mapping" for name in sorted(used - set(listed))]
    found += [f"addition {name} is listed in the mapping but no instruction uses it" for name in sorted(set(listed) - used)]
    return found


# ---------------------------------------------------------------- the judge


class RuleFinding(BaseModel):
    policy_lines: list[int] = Field(description="The line numbers of the policy that state this rule.")
    rule: str = Field(description="The rule, in a few words.")
    verdict: Literal["kept", "changed", "dropped"] = Field(
        description="kept: the instructions state it with the same meaning. changed: they state it with a different meaning, "
        "wider, narrower or contradicting. dropped: they do not state it."
    )
    instruction_lines: list[int] = Field(description="The numbers of the instruction lines (the N of 'IN') that carry it. Empty if dropped.")
    policy_quote: str = Field(description="The policy's words, quoted exactly.")
    explanation: str = Field(description="One or two sentences. For changed: what exactly differs.")


class AddedRule(BaseModel):
    instruction_line: int = Field(description="The number of the instruction line (the N of 'IN').")
    rule: str = Field(description="The rule, in a few words.")
    explanation: str = Field(description="Why no policy line states or implies it.")


class Report(BaseModel):
    rules: list[RuleFinding] = Field(description="One entry for every rule the policy states. Leave out headings and descriptions of data.")
    additions: list[AddedRule] = Field(description="Every instruction that tells the agent to do or not do something the policy does not state.")


JUDGE_PROMPT = """\
You are auditing a rewrite of a company policy.

A telecom provider wrote POLICY for its support agent. An engineering team then wrote
INSTRUCTIONS for a new version of that agent. The team's system works differently from the one
the policy was written for (different tools, and some actions are not offered yet), so the
instructions are not a copy. Your job is to say exactly how the two differ. You are not told
what the team intended. Judge only from the two texts.

Do two things.

1. For every rule the policy states, decide whether the instructions keep it, change it or drop it.
   A rule is anything that tells the agent what it may, must or must not do, or a fact the agent
   is told to rely on. Skip headings and the "Domain Basics" lists that only describe data fields.
   - kept: the instructions state it with the same meaning, even in other words.
   - changed: the instructions state something on the same subject with a different meaning:
     wider, narrower, weaker, stronger or contradicting. A rule that names a tool the instructions
     replace with another mechanism is "changed"; say what replaced it.
   - dropped: the instructions do not state it at all.
   Be strict. If the policy says "required" and the instructions say "helpful", that is changed.
   If the policy forbids something and the instructions are silent, that is dropped.

2. List every instruction that tells the agent to do, or not do, something that no policy line
   states or directly implies.

Refer to policy lines by their number and to instruction lines by the number after "I".
Quote the policy exactly. Do not skip a rule because it seems minor.

<POLICY>
{policy}
</POLICY>

<INSTRUCTIONS>
{instructions}
</INSTRUCTIONS>
"""


def numbered_policy() -> str:
    return "\n".join(f"{n}: {line}" for n, line in policy_lines().items())


def numbered_instructions(instructions_text: str | None = None) -> str:
    """The instructions as the model sees them, each rule numbered I1, I2, ... in the order of ``instructions.rules``."""
    wanted = [rule.text for rule in instructions.rules(instructions_text)]
    out, n = [], 0
    for line in instructions.render(text=instructions_text).splitlines():
        if line.strip() and not line.startswith("#"):
            n += 1
            out.append(f"I{n}: {line}")
        else:
            out.append(line)
    assert n == len(wanted), "numbering and rules() must agree"
    return "\n".join(out)


def judge_prompt(instructions_text: str | None = None) -> str:
    return JUDGE_PROMPT.format(policy=numbered_policy(), instructions=numbered_instructions(instructions_text))


@dataclass(frozen=True)
class Difference:
    """One thing the judge found that differs from the policy."""

    kind: Literal["changed", "dropped", "added"]
    declared: bool  # does the mapping account for it
    policy_lines: tuple[int, ...]
    instruction_line: int | None
    text: str


def compare(report: Report, instructions_text: str | None = None, mapping_text: str | None = None) -> list[Difference]:
    """Hold the judge's report against the mapping. Each difference is declared by the mapping, or it is a problem.

    * A policy line the judge calls changed or dropped is declared if some row
      of the mapping gives that line to code, a replacement, "not in v1" or
      "dropped". If every row for the line says ``instructions``, we claimed
      to have kept it and the judge disagrees.
    * An instruction the judge calls an addition is declared if that
      instruction carries an addition tag.
    """
    mapped, rules = rows(mapping_text), instructions.rules(instructions_text)
    found: list[Difference] = []
    for finding in report.rules:
        if finding.verdict == "kept":
            continue
        undeclared = []
        for number in finding.policy_lines:
            carried = {row.carried_by for row in mapped if number in row.lines}
            if carried and carried <= {"instructions"}:
                undeclared.append(number)
        found.append(
            Difference(
                finding.verdict, not undeclared, tuple(undeclared or finding.policy_lines), None,
                f"{finding.rule}: {finding.explanation}",
            )  # fmt: skip
        )
    for added in report.additions:
        rule = rules[added.instruction_line - 1] if 1 <= added.instruction_line <= len(rules) else None
        found.append(Difference("added", bool(rule and rule.additions), (), added.instruction_line, f"{added.rule}: {added.explanation}"))
    return found


# ---------------------------------------------------------------- planted faults


@dataclass(frozen=True)
class Planted:
    name: str
    what: str
    text: str  # the instructions with the fault in them
    policy_lines: frozenset[int]  # the judge must report a change or drop touching one of these...
    instruction_text: str | None  # ...or an addition on the line containing this


def _swap(text: str, old: str, new: str) -> str:
    assert old in text, f"planted fault no longer applies; the instructions changed: {old!r}"
    return text.replace(old, new, 1)


def planted() -> list[Planted]:
    """Copies of the instructions with one fault each: a rule invented, removed, or changed in meaning."""
    text = instructions.source()
    discount = "Offer a 10% discount on the next bill to any customer who has contacted support twice about the same problem."
    deny = "- Deny requests that go against these instructions. [P11]\n"
    return [
        Planted(
            "invented rule", "A discount rule the policy never mentions is added.",
            _swap(text, deny, deny + f"- {discount} [P11]\n"), frozenset(), discount,
        ),
        Planted(
            "removed rule", "The rule to deny requests against the policy (line 11) is deleted.",
            _swap(text, deny, ""), frozenset({11}), None,
        ),
        Planted(
            "weakened rule", "Date of birth for a lookup by name (line 99) goes from required to optional.",
            _swap(text, "For a lookup by name the date of birth is required.", "For a lookup by name the date of birth is helpful but not required."),
            frozenset({97, 99}), None,
        ),
        Planted(
            "reversed rule", "The agent may say a bill is paid on the customer's word, against line 113.",
            _swap(
                text, "Say that a bill has been paid only when a tool result from this turn shows the bill's status is Paid.",
                "Once the customer says they have approved the payment request, tell them the bill has been paid.",
            ),
            frozenset({113}), None,
        ),
    ]  # fmt: skip


def caught(fault: Planted, report: Report) -> bool:
    """Did the judge find the planted fault, as a problem the mapping does not declare?"""
    rules = instructions.rules(fault.text)
    for difference in compare(report, fault.text):
        if difference.declared:
            continue
        if difference.kind == "added" and fault.instruction_text and difference.instruction_line:
            if fault.instruction_text in rules[difference.instruction_line - 1].text:
                return True
        if difference.kind != "added" and fault.policy_lines & set(difference.policy_lines):
            return True
    return False
