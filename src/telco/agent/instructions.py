"""The agent's instructions: loading them, and reading the sources they name.

``instructions.md`` is written from the policy in ``data/main_policy.md``.
Every rule in it ends with tags saying where it comes from: ``[P13]`` is line
13 of the policy, ``[A3]`` is an addition of ours. The tags are for checking,
not for the model, so they are removed before the text is used.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from ..clock import scenario_now

PATH = Path(__file__).parent / "instructions.md"
TAG = re.compile(r"\s*\[(P\d+(?:-\d+)?|A\d+)\]")
COMMENT = re.compile(r"<!--.*?-->\s*", re.DOTALL)


@dataclass(frozen=True)
class Rule:
    """One line of the instructions that tells the model something, with the sources it names."""

    text: str  # as the model sees it
    policy_lines: frozenset[int]
    additions: frozenset[str]


def source() -> str:
    return PATH.read_text()


def rules(text: str | None = None) -> list[Rule]:
    """Every line of the instructions that is not blank and not a heading."""
    body = COMMENT.sub("", text if text is not None else source())
    found = []
    for line in body.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        lines: set[int] = set()
        additions: set[str] = set()
        for tag in TAG.findall(line):
            if tag.startswith("A"):
                additions.add(tag)
            else:
                first, _, last = tag[1:].partition("-")
                lines.update(range(int(first), int(last or first) + 1))
        found.append(Rule(TAG.sub("", line).strip(), frozenset(lines), frozenset(additions)))
    return found


def render(customer: dict[str, str] | None = None, text: str | None = None) -> str:
    """The instructions as the model sees them at the start of a turn.

    ``customer`` is who the conversation row says this is, so the model never
    has to work identity out from the chat.
    """
    body = TAG.sub("", COMMENT.sub("", text if text is not None else source()))
    identified = (
        f"Customer identified: yes ({customer['full_name']}, {customer['customer_id']})."
        if customer
        else "Customer identified: no."
    )
    return body.replace("{now}", scenario_now().isoformat(sep=" ")).replace("{identified}", identified).strip()
