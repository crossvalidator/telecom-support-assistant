"""The job that writes a summary of a long conversation's older turns.

A turn's end asks for a summary by putting a ``compact_conversation`` job
(``jobs.py``) on a queue of its own. No turn waits for it. This workflow
reads the turns to summarise, asks a model for a summary in the agent's
fields, and saves it (``summaries.py``). A turn that starts after that is
sent the summary.

The job always leaves a record. With a summary: a decision with the outcome
``compacted``. Without one: a decision with the outcome ``failed`` and the
reason, and an error in the log. A failed job is not tried again; the next
turn that ends over the limit asks for a new one.

Nothing here knows about one agent. An agent registers its ``Summary`` and
the model to write it with under a name, and a job carries that name.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

from dbos import DBOS
from pydantic_ai import Agent
from pydantic_ai.exceptions import UnexpectedModelBehavior

from .. import conversations
from ..config import settings
from ..observability import logs
from . import replacements, summaries
from .compaction import COMPACTED, FAILED, Compaction, Summary
from .elision import characters

log = logging.getLogger("telco.compacting")


@dataclass(frozen=True)
class Registered:
    summary: Summary
    writer: Agent[None, Any]  # asks the model for an answer in the summary's fields
    model: str  # the model's name, saved with each summary it writes


# Filled when the process starts, as each agent's module is loaded. No request writes to it.
SUMMARIES: dict[str, Registered] = {}


def register(name: str, summary: Summary, *, model: Any, model_name: str) -> None:
    """Make an agent's summaries available to jobs that carry ``name``.

    ``model`` is whatever the model library takes: a "provider:model" string
    or a model object. It is set up now, so a provider with no key stops the
    process at its start, not at its first long conversation.
    """
    try:
        writer = Agent(
            model,
            name=f"{name}_summary",
            output_type=summary.schema,
            instructions=summary.instructions,
            retries={"output": settings.compaction_answer_retries},
            # timeout is the provider client's own; the limit on a whole attempt is in the step. max_retries: the
            # client makes no retries of its own, because the step is what retries.
            model_settings={"timeout": settings.compaction_timeout_seconds, "max_retries": 0, "max_tokens": settings.compaction_max_summary_tokens},
        )
    except Exception as error:  # a real model with no key
        raise RuntimeError(f"cannot set up the summarising model {model_name!r}: {error}. Give its provider an API key, or leave COMPACTION_MODEL empty.") from error
    SUMMARIES[name] = Registered(summary, writer, model_name)


def _why(error: BaseException) -> str:
    """An error as the reason saved with a failed job. A step that ran out of attempts says what its last attempt met."""
    said = f"{type(error).__name__}: {error}"
    attempts = getattr(error, "errors", None)  # DBOS's "retries exceeded" keeps each attempt's own error
    if attempts:
        said += f". Last attempt: {type(attempts[-1]).__name__}: {attempts[-1]}"
    return said[:500]


# ---------------------------------------------------------------- steps


@DBOS.step(
    name="write_summary", retries_allowed=True, max_attempts=settings.step_max_attempts,
    interval_seconds=settings.step_retry_interval_seconds, backoff_rate=settings.step_backoff_rate,
)  # fmt: skip
async def write_summary(job: dict[str, Any]) -> dict[str, Any]:
    """Read the turns to summarise and ask the model for their summary.

    Reading and asking are one step, so the text the model is sent, which can
    be very long, is not saved as a step's result. An attempt that raises (the
    provider is down, the call took too long) is tried again. An answer that
    still does not fit the fields after being asked for again is not: it is
    returned as a failure, with nothing raised.
    """
    registered = SUMMARIES[job["summary"]]
    conversation_id = job["conversation_id"]
    previous = await summaries.get(job["previous_compaction_id"])
    if job["previous_compaction_id"] and previous is None:
        raise LookupError(f"the summary {job['previous_compaction_id']} this one starts from was not found")
    text = Compaction.transcript(
        await conversations.history(conversation_id), await replacements.of(conversation_id), previous, job["through_turn_id"]
    )
    try:
        async with asyncio.timeout(settings.compaction_timeout_seconds):
            result = await registered.writer.run(text)
        summary = registered.summary.check(result.output)
    except UnexpectedModelBehavior as error:
        return {"outcome": FAILED, "reason": _why(error)}
    usage = result.usage
    return {
        "outcome": COMPACTED, "summary": summary, "characters_before": len(text), "characters_after": characters(summary),
        "usage": {"model_calls": usage.requests, "input_tokens": usage.input_tokens, "output_tokens": usage.output_tokens},
    }  # fmt: skip


def _settings(job: dict[str, Any], registered: Registered | None) -> dict[str, Any]:
    """What is saved beside the decision: the limits that led to the job, what it was to cover, and what wrote it."""
    return {
        **job["settings"], "through_turn_id": job["through_turn_id"], "previous_compaction_id": job["previous_compaction_id"],
        "summary": job["summary"], "model": registered.model if registered else None,
        "schema_version": registered.summary.version if registered else None,
    }  # fmt: skip


@DBOS.step(name="save_summary", retries_allowed=True, max_attempts=5, interval_seconds=0.5, backoff_rate=2.0)
async def save_summary(job: dict[str, Any], written: dict[str, Any]) -> dict[str, Any]:
    registered = SUMMARIES[job["summary"]]
    await summaries.save(
        conversation_id=job["conversation_id"], turn_id=job["turn_id"], through_turn_id=job["through_turn_id"],
        summary=written["summary"], version=registered.summary.version, characters_before=written["characters_before"],
        characters_after=written["characters_after"], tokens_at_trigger=job["tokens_at_trigger"], settings=_settings(job, registered),
    )  # fmt: skip
    log.info(
        "conversation compacted",
        extra={
            "through_turn_id": job["through_turn_id"], "characters_before": written["characters_before"],
            "characters_after": written["characters_after"], "model": registered.model, **written["usage"],
        },
    )  # fmt: skip
    return {"outcome": COMPACTED, "decision_id": summaries.decision_id(job["turn_id"]), "through_turn_id": job["through_turn_id"]}


@DBOS.step(name="record_compaction_failure", retries_allowed=True, max_attempts=5, interval_seconds=0.5, backoff_rate=2.0)
async def record_failure(job: dict[str, Any], reason: str) -> dict[str, Any]:
    await summaries.fail(
        conversation_id=job["conversation_id"], turn_id=job["turn_id"], tokens_at_trigger=job["tokens_at_trigger"], reason=reason,
        settings=_settings(job, SUMMARIES.get(job["summary"])),
    )  # fmt: skip
    log.error("compacting the conversation failed", extra={"through_turn_id": job["through_turn_id"], "reason": reason})
    return {"outcome": FAILED, "decision_id": summaries.decision_id(job["turn_id"]), "reason": reason}


# ---------------------------------------------------------------- the workflow


@DBOS.workflow(name="compact_conversation", max_recovery_attempts=settings.compaction_max_recovery_attempts)
async def compact_conversation(job: dict[str, Any]) -> dict[str, Any]:
    """``job``: see ``jobs.compact_conversation``. Returns the outcome and the ID of the decision that records it."""
    with logs.bind(conversation_id=job["conversation_id"], turn_id=job["turn_id"], workflow_id=DBOS.workflow_id):
        if job["summary"] not in SUMMARIES:
            return await record_failure(job, f"no summary is registered as {job['summary']!r}")
        try:
            written = await write_summary(job)
            if written["outcome"] == FAILED:
                return await record_failure(job, written["reason"])
            return await save_summary(job, written)
        except Exception as error:
            return await record_failure(job, _why(error))
