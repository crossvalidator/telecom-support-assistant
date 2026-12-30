"""Elision: old tool results are replaced, in what the model is sent, by a short marker.

A long conversation is mostly old tool results. This service decides which of
them to replace and builds the shortened conversation. It never changes the
saved messages: a *replacement* is a separate record that says
"the result of this tool call is sent as this marker".

Nothing here knows about one agent's tools, a database, a clock or a model.
An agent gives the service a table of rules, one per tool. The functions are
plain code over data, so the same input always gives the same output.

The data it works on:

* ``turns``: the saved conversation, oldest first, as ``[{"turn_id", "messages"}]``.
  The messages are the model library's saved JSON.
* ``replacements``: the replacements made so far, each as ``plan`` returns them.
* a *decision*: what was decided at the start of one turn, as ``plan`` returns it.

A tool result is named by its turn and its tool call ID together. A tool call
ID is only known to be unique within one turn.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable, Iterator

# How the model library marks a tool's result among a message's parts, and a model's answer among messages.
TOOL_RESULT = "tool-return"
MODEL_ANSWER = "response"

# The outcome of a decision.
ELIDED = "elided"  # results were replaced
NOT_WORTHWHILE = "not_worthwhile"  # some could be replaced, but too little would be freed
NOTHING_TO_REMOVE = "nothing_to_remove"  # no result may be replaced


@dataclass(frozen=True)
class Rule:
    """How one tool's old results are replaced.

    ``marker`` is given the tool's name and the result, and returns what the
    model is sent in its place. ``version`` is saved with every replacement the rule
    writes; raise it when the marker changes.
    """

    version: int
    marker: Callable[[str, Any], Any]


# In a table of rules: this tool's results are never replaced.
NEVER = None


@dataclass(frozen=True)
class Limits:
    """The two numbers that depend on the model in use, in tokens."""

    trigger_tokens: int  # a decision is taken when the conversation has reached this
    min_freed_tokens: int  # and replaces results only if that frees at least this

    @classmethod
    def for_model(cls, by_model: dict[str, dict[str, int]], model: str) -> "Limits":
        """The limits of ``model`` in a map from model name to limits, or those under ``"default"``."""
        return cls(**by_model.get(model, by_model["default"]))


def call_again(tool: str, result: Any) -> dict[str, Any]:
    """A marker for any tool whose result can simply be fetched again."""
    return {"elided": True, "message": f"This result was removed to save space and may be out of date. Call {tool} again if you need it."}


def characters(content: Any) -> int:
    """The length of a result or a marker, as the JSON it is saved as."""
    return len(json.dumps(content, ensure_ascii=False))


def measured(turns: list[dict[str, Any]]) -> tuple[int, str | None]:
    """How large the conversation is, by the provider's own count, and the turn that count comes from.

    The last model answer that reports its tokens gives the size: what the
    model was sent for it (cached tokens included) plus the answer itself. A
    conversation with no such answer has size 0 and no turn, so no decision
    is taken.

    The turn matters to a caller that changes what the model is sent between
    turns: the count describes what that turn was sent, and nothing else.
    """
    for turn in reversed(turns):
        for message in reversed(turn["messages"]):
            usage = message.get("usage") or {}
            if message.get("kind") == MODEL_ANSWER and usage.get("input_tokens"):
                return usage["input_tokens"] + (usage.get("output_tokens") or 0), turn["turn_id"]
    return 0, None


def tokens(turns: list[dict[str, Any]]) -> int:
    """How large the conversation is: the size ``measured`` gives."""
    return measured(turns)[0]


def _results(turns: list[dict[str, Any]]) -> Iterator[tuple[str, dict[str, Any]]]:
    """Every tool result in the conversation, oldest first, with the turn it belongs to."""
    for turn in turns:
        for message in turn["messages"]:
            for part in message.get("parts", []):
                if part.get("part_kind") == TOOL_RESULT:
                    yield turn["turn_id"], part


def _key(replacement: dict[str, Any]) -> tuple[str, str]:
    return replacement["target_turn_id"], replacement["target_tool_call_id"]


class Elision:
    """One agent's elision: its rules and its limits.

    ``rules`` lists each tool with a ``Rule`` or with ``NEVER``. A tool that
    is not listed is treated as ``NEVER``. ``tools`` names the tools that are
    switched on; ``None`` means every tool with a rule.
    """

    def __init__(
        self, rules: dict[str, Rule | None], *, limits: Limits, characters_per_token: float,
        keep_recent_results: int, min_result_characters: int, tools: frozenset[str] | None = None,
    ) -> None:  # fmt: skip
        self.rules = rules
        self.limits = limits
        self.characters_per_token = characters_per_token
        self.keep_recent_results = keep_recent_results
        self.min_result_characters = min_result_characters
        self.tools = tools

    def settings(self) -> dict[str, Any]:
        """The numbers a decision was taken with, to be saved beside it."""
        return {
            "trigger_tokens": self.limits.trigger_tokens, "min_freed_tokens": self.limits.min_freed_tokens,
            "characters_per_token": self.characters_per_token, "keep_recent_results": self.keep_recent_results,
            "min_result_characters": self.min_result_characters, "tools": sorted(self.tools) if self.tools is not None else None,
        }  # fmt: skip

    def plan(self, turns: list[dict[str, Any]], replacements: list[dict[str, Any]], size: int) -> dict[str, Any] | None:
        """The decision to record at the start of a turn, or ``None`` while the conversation is under the trigger.

        ``size`` is the conversation's size in tokens (see ``tokens``). A
        decision replaces every result it may, except the most recent few, and
        only if that frees enough to be worth the provider rebuilding its
        cache. It has no target size, because none can be promised.

        The decision is returned as ``{"outcome", "tokens_at_trigger",
        "tokens_freed", "replacements"}``. ``tokens_freed`` is an estimate from the
        results' length, and 0 when nothing was replaced.
        """
        if size < self.limits.trigger_tokens:
            return None
        done = {_key(replacement) for replacement in replacements}
        removable = [
            (turn_id, part)
            for turn_id, part in _results(turns)
            if self._rule(part["tool_name"]) is not None
            and (turn_id, part["tool_call_id"]) not in done
            and characters(part["content"]) >= self.min_result_characters
        ]
        if self.keep_recent_results:
            removable = removable[: -self.keep_recent_results]
        new = [replacement for replacement in (self._replacement(turn_id, part) for turn_id, part in removable) if replacement is not None]
        nothing = {"outcome": NOTHING_TO_REMOVE, "tokens_at_trigger": size, "tokens_freed": 0, "replacements": []}
        if not new:
            return nothing
        freed = int(sum(replacement["characters_before"] - replacement["characters_after"] for replacement in new) / self.characters_per_token)
        if freed < self.limits.min_freed_tokens:
            return {**nothing, "outcome": NOT_WORTHWHILE}
        return {**nothing, "outcome": ELIDED, "tokens_freed": freed, "replacements": new}

    @staticmethod
    def view(turns: list[dict[str, Any]], replacements: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The messages the model is given: the saved ones, with each replaced result sent as its marker.

        Nothing passed in is changed. A message with no replaced result is
        returned as it is; one with a replaced result is copied.
        """
        markers = {_key(replacement): replacement["replaced_with"] for replacement in replacements}
        messages: list[dict[str, Any]] = []
        for turn in turns:
            for message in turn["messages"]:
                parts = [
                    {**part, "content": markers[(turn["turn_id"], part["tool_call_id"])]}
                    if part.get("part_kind") == TOOL_RESULT and (turn["turn_id"], part["tool_call_id"]) in markers
                    else part
                    for part in message.get("parts", [])
                ]
                changed = any(new is not old for new, old in zip(parts, message.get("parts", [])))
                messages.append({**message, "parts": parts} if changed else message)
        return messages

    def _rule(self, tool: str) -> Rule | None:
        if self.tools is not None and tool not in self.tools:
            return None
        return self.rules.get(tool)

    def _replacement(self, turn_id: str, part: dict[str, Any]) -> dict[str, Any] | None:
        """The replacement of one result, or ``None`` if its marker would be no shorter than the result."""
        rule = self._rule(part["tool_name"])
        assert rule is not None
        marker = rule.marker(part["tool_name"], part["content"])
        before, after = characters(part["content"]), characters(marker)
        if after >= before:
            return None
        return {
            "target_turn_id": turn_id, "target_tool_call_id": part["tool_call_id"], "tool": part["tool_name"],
            "replaced_with": marker, "rule_version": rule.version, "characters_before": before, "characters_after": after,
        }  # fmt: skip
