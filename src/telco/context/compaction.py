"""Compaction: the older turns of a long conversation are replaced, in what the model is sent, by one summary.

Elision (``elision.py``) shortens old tool results and nothing else. The
customer's messages and the replies keep adding up. Compaction replaces every
turn up to and including one named turn with a summary of them, and the turns
after it are sent whole. It never changes the saved messages.

A summary is not free text. Each agent supplies a ``Summary``: a schema that
says what to extract, and the instructions for the model that writes it.
Nothing here knows about one agent, a database, a clock or a model. The
functions are plain code over data, so the same input always gives the same
output.

The data it works on:

* ``turns``: the saved conversation, oldest first, as ``[{"turn_id", "messages"}]``.
  The messages are the model library's saved JSON.
* a *compaction*: one finished summary, as ``{"decision_id", "through_turn_id", "summary"}``.
  ``through_turn_id`` is the last turn the summary covers, and ``summary`` is
  the summary itself, as JSON that fits the agent's schema.
* ``replacements``: elision's replacements, as ``Elision.plan`` returns them.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

from .elision import Elision

# The outcome of a compaction, as recorded.
COMPACTED = "compacted"  # a summary was written
FAILED = "failed"  # the job ended without one

# What the model is told about the summary it is sent. The summary's JSON follows it.
PREFACE = (
    "This is a summary of the earlier part of this conversation, written to save space. "
    "The messages after it are the most recent ones, in full."
)


@dataclass(frozen=True)
class Summary:
    """What one agent's summaries hold, and how the model is asked for one.

    ``schema`` is a Pydantic class: its fields, and the description on each,
    say what to extract. ``version`` is saved with every summary; raise it
    when the schema changes. A saved summary is always sent as it was saved,
    so a change affects only summaries written after it.
    """

    version: int
    schema: type[BaseModel]
    instructions: str

    def check(self, answer: Any) -> dict[str, Any]:
        """``answer`` as JSON that fits the schema. Raises if it does not fit."""
        checked = answer if isinstance(answer, self.schema) else self.schema.model_validate(answer)
        return checked.model_dump(mode="json")


@dataclass(frozen=True)
class Limits:
    """The two numbers that depend on the model in use, in tokens."""

    trigger_tokens: int  # a summary is asked for when a turn ends with the conversation at this size
    handoff_tokens: int  # a turn that starts at this size is handed to a person and the model is not called

    @classmethod
    def for_model(cls, by_model: dict[str, dict[str, int]], model: str) -> "Limits":
        """The limits of ``model`` in a map from model name to limits, or those under ``"default"``."""
        return cls(**by_model.get(model, by_model["default"]))


def _position(turns: list[dict[str, Any]], turn_id: str | None) -> int:
    """Where a turn is in the conversation, counted from 0, or -1 if it is not there."""
    return next((at for at, turn in enumerate(turns) if turn["turn_id"] == turn_id), -1)


def _covered(turns: list[dict[str, Any]], compaction: dict[str, Any] | None) -> int:
    """How many turns from the start a summary covers. 0 with no summary."""
    return _position(turns, compaction["through_turn_id"]) + 1 if compaction else 0


def _text(content: Any) -> str:
    return content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)


class Compaction:
    """One agent's compaction: its limits and how many recent turns stay whole."""

    def __init__(self, *, limits: Limits, keep_recent_turns: int, characters_per_token: float) -> None:
        self.limits = limits
        self.keep_recent_turns = keep_recent_turns
        self.characters_per_token = characters_per_token

    def settings(self) -> dict[str, Any]:
        """The numbers a compaction was planned with, to be saved beside it."""
        return {
            "trigger_tokens": self.limits.trigger_tokens, "handoff_tokens": self.limits.handoff_tokens,
            "keep_recent_turns": self.keep_recent_turns,
        }  # fmt: skip

    def plan(self, turns: list[dict[str, Any]], current: dict[str, Any] | None, size: int) -> dict[str, Any] | None:
        """What to summarise now that a turn has ended, or ``None`` if nothing should be.

        ``turns`` includes the turn that just ended, ``current`` is the summary
        that turn was sent (``None`` if it was sent none), and ``size`` is the
        conversation's size in tokens.

        The most recent turns stay whole. The summary is to cover every turn
        before them, and is returned as ``{"through_turn_id",
        "tokens_at_trigger"}``. Nothing is planned under the limit, while
        there are no turns before the recent ones, or when ``current`` already
        covers them all.
        """
        if size < self.limits.trigger_tokens:
            return None
        through = len(turns) - self.keep_recent_turns  # how many turns from the start the new summary would cover
        if through <= 0 or through <= _covered(turns, current):
            return None
        return {"through_turn_id": turns[through - 1]["turn_id"], "tokens_at_trigger": size}

    def too_long(self, size: int) -> bool:
        """Whether a conversation of this size is past what a turn may be started with."""
        return size >= self.limits.handoff_tokens

    @staticmethod
    def view(turns: list[dict[str, Any]], compaction: dict[str, Any] | None) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        """What takes the place of the summarised turns, and the turns that are sent whole.

        The first is one message, in the model library's saved JSON, holding
        ``PREFACE`` and the summary. With no summary it is ``None`` and every
        turn is returned. Nothing passed in is changed.
        """
        if compaction is None:
            return None, turns
        text = f"{PREFACE}\n\n{json.dumps(compaction['summary'], ensure_ascii=False)}"
        message = {"kind": "request", "parts": [{"part_kind": "user-prompt", "content": text}]}
        return message, turns[_covered(turns, compaction) :]

    @staticmethod
    def transcript(
        turns: list[dict[str, Any]], replacements: list[dict[str, Any]], previous: dict[str, Any] | None, through_turn_id: str
    ) -> str:
        """What the model that writes a summary reads: the turns to summarise, as one text.

        The turns are those after ``previous`` (the summary before this one,
        if any) up to and including ``through_turn_id``. They are written as
        the model was sent them: a tool result that elision replaced appears
        as its marker. Each turn is headed by its number in the whole
        conversation, counted from 1, and the text starts with the previous
        summary.

        It is one text, not the original messages, because those hold tool
        calls, and some providers refuse tool calls when the tools are not
        sent with them.
        """
        first, last = _covered(turns, previous), _position(turns, through_turn_id)
        if last < 0:
            raise ValueError(f"turn {through_turn_id} is not in the conversation")
        lines: list[str] = []
        if previous is not None:
            lines += [f"Summary of turns 1 to {first}:", json.dumps(previous["summary"], ensure_ascii=False), ""]
        for number in range(first, last + 1):
            lines.append(f"Turn {number + 1}")
            for message in Elision.view([turns[number]], replacements):
                lines += [line for part in message.get("parts", []) if (line := _line(part)) is not None]
            lines.append("")
        return "\n".join(lines).rstrip() + "\n"

    def estimate(self, messages: list[dict[str, Any]]) -> int:
        """The size of these messages in tokens, estimated from their length.

        For the one case with no provider's count to go by: the first turn
        that is sent a new summary. It counts what was said, each tool call's
        arguments and each tool result, and leaves out the instructions and
        the tools' own descriptions. With a figure measured on tool results
        it errs high for ordinary text, which has more characters per token.
        """
        length = 0
        for message in messages:
            for part in message.get("parts", []):
                if part.get("part_kind") == "tool-call":
                    length += len(_text(part.get("args") or ""))
                elif part.get("content") is not None:
                    length += len(_text(part["content"]))
        return int(length / self.characters_per_token)


def _line(part: dict[str, Any]) -> str | None:
    """One part of a saved message as a line of the transcript, or ``None`` for a part that says nothing to a reader."""
    kind = part.get("part_kind")
    if kind == "user-prompt":
        return f"User: {_text(part['content'])}"
    if kind == "text":
        return f"Assistant: {part['content']}" if part.get("content") else None
    if kind == "tool-call":
        return f"Assistant called {part['tool_name']} with {_text(part.get('args') or {})}"
    if kind == "tool-return":
        return f"Result of {part['tool_name']}: {_text(part['content'])}"
    if kind == "retry-prompt":
        # Sent back to the model: a tool's error, or a reply that was not accepted.
        about = f"{part['tool_name']} failed" if part.get("tool_name") else "The reply was not accepted"
        return f"{about}: {_text(part['content'])}"
    return None  # the model's own reasoning, and anything this does not know
