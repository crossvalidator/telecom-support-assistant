"""agent_turn: one turn of the conversation, as a DBOS workflow.

A turn is one message in and one reply out:

    begin_turn      queued -> running; load who the customer is and what was said before
    the agent       model calls and tool calls, each a saved step
    finish_turn     save the reply and the new messages; running -> completed

Between turns nothing runs. A conversation can last for days as rows in
Postgres, and any worker can run its next turn.

How this survives a crash: every model call and every tool is a step, so its
answer is saved. A restarted worker runs this function again from the top and
reads each saved answer back instead of calling the model or the tool again.

Interrupting: the customer may stop a turn at any moment. The request is a
timestamp on the turn's row. The turn reads it before every model call, and
several times a second while a reply is streaming, and then stops. Nothing it
had done is thrown away: the tool results, and the part of the reply already
written, stay in the conversation, followed by a note that the turn was
interrupted. The next message carries on from there.

What the model cannot do here: tools run one at a time; the customer comes
from the conversation row; a payment is only ever *started* by a tool, and
its outcome is only ever *read* from the database.
"""

from __future__ import annotations

import asyncio
import logging
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, AsyncIterable, AsyncIterator

from dbos import DBOS
from pydantic_ai import Agent, ModelRetry, RunContext, ToolOutput, capture_run_messages
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.durable_exec.dbos import DBOSDurability
from pydantic_ai.exceptions import RunCancelled, UsageLimitExceeded
from pydantic_ai.messages import (
    AgentStreamEvent,
    FunctionToolCallEvent,
    FunctionToolResultEvent,
    ModelMessage,
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelResponse,
    ModelResponseRejectedEvent,
    PartDeltaEvent,
    PartStartEvent,
    TextPart,
    TextPartDelta,
    UserPromptPart,
)
from pydantic_ai.models import StreamedResponse
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.usage import RunUsage, UsageLimits

from .. import conversations, events, telecom
from ..config import settings
from ..observability import logs
from . import citations, fake_model, instructions, statements
from .tools import Deps, tools, transfer_to_human_agents

log = logging.getLogger("telco.agent")

class LimitReached(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


# Marks a model answer that was cut short because the customer interrupted. It is saved with the
# answer, so a re-run of the workflow reads the same mark and stops at the same place.
INTERRUPTED = "interrupted_by_customer"

# What the model is told, at the end of a turn that gave no finished reply, so the next turn knows why.
WHY_NO_REPLY = {
    "cancelled": "The user interrupted the previous turn. Anything written of the reply before that is above; the rest was never sent.",
    "stopped": "The previous turn was stopped before a reply because it reached a limit on its work.",
    "failed": "The previous turn ended with an internal error before a reply.",
}


# ---------------------------------------------------------------- steps


@DBOS.step(name="begin_turn")
async def begin_turn(job: dict[str, Any]) -> dict[str, Any]:
    def read() -> dict[str, Any]:
        turn = conversations.begin_turn(job["turn_id"], model_name())
        if turn is None:
            return {"outcome": "not_runnable"}
        customer_id = conversations.customer_of(job["conversation_id"])
        customer = telecom.customer(customer_id) if customer_id else None
        return {
            "outcome": "started",
            "customer": {"customer_id": customer_id, "full_name": customer["full_name"]} if customer else None,
            "history": conversations.history(job["conversation_id"]),
        }

    started = await asyncio.to_thread(read)
    if started["outcome"] == "started":
        await events.from_step(job["conversation_id"], "turn_start", {"turn_id": job["turn_id"], "origin": job["origin"], "text": job["text"]})
    return started


@DBOS.step(name="progress")
async def progress(turn_id: str) -> dict[str, Any]:
    """How long the turn has run and whether it was asked to stop. A step, so a re-run of the workflow sees what it saw the first time."""
    return await asyncio.to_thread(conversations.progress, turn_id)


@DBOS.step(name="finish_turn", retries_allowed=True, max_attempts=5, interval_seconds=0.5, backoff_rate=2.0)
async def finish_turn(job: dict[str, Any], ended: dict[str, Any], messages: list[Any]) -> dict[str, Any]:
    """Save the reply and the messages in one transaction, then tell whoever is watching."""
    turn_id, conversation_id = job["turn_id"], job["conversation_id"]
    await asyncio.to_thread(
        conversations.finish_turn, turn_id=turn_id, conversation_id=conversation_id, status=ended["status"],
        reason=ended["reason"], reply=ended["reply"], references=ended["references"], messages=messages, usage=ended["usage"],
    )  # fmt: skip
    result = {"turn_id": turn_id, "origin": job["origin"], **ended}
    log.info("turn ended", extra={"status": ended["status"], "reason": ended["reason"], **ended["usage"]})
    await events.from_step(conversation_id, "turn_end", result)
    return result


# ---------------------------------------------------------------- limits


@dataclass
class Guard(AbstractCapability[Deps]):
    """The points where a turn is stopped: before every model call, and after one that was cut short.

    Both decisions are read from saved step results (``progress``, and the
    mark on the model's answer), never from the clock or the database
    directly, so a re-run of the workflow stops at exactly the same place.
    """

    async def before_model_request(self, ctx: RunContext[Deps], request_context: Any) -> Any:
        now = await progress(ctx.deps.turn_id)
        if now["cancel"]:
            ctx.cancel()  # ends the run with RunCancelled, keeping everything done so far
        elif now["seconds"] > settings.turn_max_seconds:
            raise LimitReached("time_limit")
        return request_context

    async def after_model_request(self, ctx: RunContext[Deps], *, request_context: Any, response: ModelResponse) -> ModelResponse:
        if (response.metadata or {}).get(INTERRUPTED):
            ctx.cancel()
        return response


class Interruptible(WrapperModel):
    """Any model, whose streamed answer stops when the turn is asked to stop.

    This runs inside the model-call step. Between pieces of the answer it
    looks at the turn's row, at most every ``cancel_poll_seconds``. On a
    request to stop it ends the stream there and marks the answer, so the step
    saves a short answer instead of failing, and is not retried.
    """

    @asynccontextmanager
    async def request_stream(self, messages: Any, model_settings: Any, model_request_parameters: Any, run_context: Any = None) -> AsyncIterator[StreamedResponse]:
        # The step runs in the workflow's task, so the turn ID bound for logging is the one in progress.
        turn_id = logs.bound().get("turn_id")
        async with super().request_stream(messages, model_settings, model_request_parameters, run_context) as stream:
            if turn_id is not None:
                pieces = stream._get_event_iterator  # the one place this file leans on the library's internals

                async def asked_to_stop() -> bool:
                    if not await asyncio.to_thread(conversations.cancel_requested, turn_id):
                        return False
                    stream.metadata = {**(stream.metadata or {}), INTERRUPTED: True}
                    log.info("model answer interrupted by the customer")
                    return True

                async def until_interrupted() -> AsyncIterator[Any]:
                    checked = time.monotonic()
                    async for event in pieces():
                        yield event
                        if time.monotonic() - checked >= settings.cancel_poll_seconds:
                            checked = time.monotonic()
                            if await asked_to_stop():
                                return
                    # Once more when the answer is complete: an answer that asks for a tool must not
                    # start that tool after the customer said stop.
                    await asked_to_stop()

                stream._get_event_iterator = until_interrupted  # type: ignore[method-assign]
            yield stream


# ---------------------------------------------------------------- streaming


async def stream_events(ctx: RunContext[Deps], stream: AsyncIterable[AgentStreamEvent]) -> None:
    """Publish what the model is saying and doing, as it happens.

    For model output this runs inside the model-call step. If that step is
    being retried, watchers are first told to throw away the text the failed
    attempt had streamed. The same is said when a finished reply is sent back
    to the model because its references did not check out.
    """
    conversation_id = ctx.deps.conversation_id
    links = citations.LinkStream(citations.sections_in(ctx.messages))
    n = 0

    async def say(type: str, data: dict[str, Any]) -> None:
        nonlocal n
        await events.from_step(conversation_id, type, {"turn_id": ctx.deps.turn_id, **data}, n=n)
        n += 1

    async def text(piece: str) -> None:
        if n == 0 and events.current_attempt() > 1:
            await say("step_reset", {"why": "model_call_retried"})
        ready = links.feed(piece)
        if ready:
            await say("model_text", {"text": ready})

    async for event in stream:
        if isinstance(event, PartStartEvent) and isinstance(event.part, TextPart) and event.part.content:
            await text(event.part.content)
        elif isinstance(event, PartDeltaEvent) and isinstance(event.delta, TextPartDelta):
            await text(event.delta.content_delta)
        elif isinstance(event, FunctionToolCallEvent):
            await say("tool_call", {"tool": event.part.tool_name, "args": event.part.args_as_dict()})
        elif isinstance(event, FunctionToolResultEvent):
            await say("tool_result", {"tool": event.part.tool_name, "result": event.part.content})
        elif isinstance(event, ModelResponseRejectedEvent):
            await say("step_reset", {"why": "reply_sent_back"})
    rest = links.flush()
    if rest:
        await say("model_text", {"text": rest})


# ---------------------------------------------------------------- the agent


def build_model() -> Interruptible:
    return Interruptible(fake_model.build() if settings.model_agent == "fake" else settings.model_agent)


def model_name() -> str:
    return "fake-agent" if settings.model_agent == "fake" else settings.model_agent


try:
    assistant = Agent(
        build_model(),
        name="support_agent",
        deps_type=Deps,
        # Plain text, or a transfer. Calling transfer_to_human_agents ends the run and its fixed message is the reply.
        output_type=[str, ToolOutput(transfer_to_human_agents, name="transfer_to_human_agents")],
        # The same text for every customer and every turn, so a provider can cache it along with the tools.
        instructions=instructions.static(),
        toolsets=[tools],
        retries={"tools": 1, "output": settings.reply_max_retries},
        # cache: the library marks the tools, the static instructions and the growing conversation for the
        # provider's prompt cache (explicit breakpoints for Anthropic; OpenAI caches long prompts itself).
        model_settings={"timeout": settings.model_timeout_seconds, "cache": True},
        capabilities=[
            Guard(),
            DBOSDurability(
                event_stream_handler=stream_events,
                # One tool call at a time: the policy's own rule, and what keeps saved steps in a fixed order.
                parallel_execution_mode="sequential",
                model_step_config={
                    "retries_allowed": True,
                    "max_attempts": settings.step_max_attempts,
                    "interval_seconds": settings.step_retry_interval_seconds,
                    "backoff_rate": settings.step_backoff_rate,
                },
            ),
        ],
    )
except Exception as error:  # a real model with no key
    raise RuntimeError(
        f"cannot set up the model {settings.model_agent!r}: {error}. Give its provider an API key, or set MODEL_AGENT=fake to run for free."
    ) from error


@assistant.instructions
async def instructions_for_this_turn(ctx: RunContext[Deps]) -> str:
    """The one line that changes: who the conversation row says this is. It comes after the static instructions."""
    return instructions.identity(ctx.deps.customer)


@assistant.output_validator
async def check_references(ctx: RunContext[Deps], reply: str) -> str:
    """A reply may only cite sections a search returned. Otherwise it goes back to the model."""
    if ctx.tool_name:  # the transfer message, written by code
        return reply
    searched = any(part.part_kind == "tool-return" and part.tool_name == citations.SEARCH_TOOL and part.content.get("results")
                   for message in _this_turn(ctx) for part in message.parts)  # fmt: skip
    wrong = citations.problem(reply, citations.sections_in(ctx.messages), searched=searched, first_try=ctx.retry == 0)
    if wrong:
        log.warning("reply sent back to the model", extra={"why": wrong[:80]})
        raise ModelRetry(wrong)
    return reply


def _this_turn(ctx: RunContext[Deps]) -> list[Any]:
    """The messages of the run in progress: everything from the last message that came with the history."""
    return [message for message in ctx.messages if getattr(message, "run_id", None) == ctx.run_id]


# ---------------------------------------------------------------- workflow


@DBOS.workflow(name="agent_turn")
async def agent_turn(job: dict[str, Any]) -> dict[str, Any]:
    """``job``: see ``jobs.agent_turn``. Returns the turn's status, reason, reply and references."""
    with logs.bind(conversation_id=job["conversation_id"], turn_id=job["turn_id"], workflow_id=DBOS.workflow_id):
        started = await begin_turn(job)
        if started["outcome"] != "started":
            return started  # the turn does not exist or has already ended; nothing to do
        return await _run(job, started)


async def _run(job: dict[str, Any], started: dict[str, Any]) -> dict[str, Any]:
    deps = Deps(conversation_id=job["conversation_id"], turn_id=job["turn_id"], customer=started["customer"])
    history = ModelMessagesTypeAdapter.validate_python(started["history"])
    usage = RunUsage()
    ended: dict[str, Any] = {"status": "completed", "reason": None, "reply": None, "references": []}
    said: str | None = None  # the reply, or as much of it as was written, with the model's own markers
    with capture_run_messages() as seen:
        try:
            result = await assistant.run(
                job["text"],
                deps=deps,
                message_history=history,
                usage=usage,
                usage_limits=UsageLimits(request_limit=settings.turn_max_model_calls, tool_calls_limit=settings.turn_max_tool_calls),
            )
            said, seen = result.output, result.all_messages()
        except RunCancelled as stop:
            ended.update(status="cancelled", reason="cancel_requested")
            seen = stop.all_messages()
            said = _cut_short(seen)
        except LimitReached as stop:
            ended.update(status="stopped", reason=stop.reason)
        except UsageLimitExceeded as stop:
            ended.update(status="stopped", reason="max_tool_calls" if "tool_calls_limit" in str(stop) else "max_model_calls")
        except Exception as error:
            log.error("turn failed", extra={"error": f"{type(error).__name__}: {error}"}, exc_info=True)
            ended.update(status="failed", reason="agent_error")

    new = _kept(job, seen[len(history) :], ended["status"])
    if said:
        sections = citations.sections_in(seen)
        ended["reply"] = citations.render(said, sections)
        ended["references"] = citations.references(said, sections)
    ended["usage"] = {
        "model_calls": usage.requests, "tool_calls": usage.tool_calls, "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens, "cache_read_tokens": usage.cache_read_tokens,
        "cache_write_tokens": usage.cache_write_tokens,
    }  # fmt: skip
    return await finish_turn(job, ended, ModelMessagesTypeAdapter.dump_python(new, mode="json"))


def _cut_short(messages: list[ModelMessage]) -> str | None:
    """The text of a reply that was interrupted part-way, if the turn ended on one."""
    last = messages[-1] if messages else None
    if isinstance(last, ModelResponse) and (last.metadata or {}).get(INTERRUPTED):
        return "".join(part.content for part in last.parts if isinstance(part, TextPart)) or None
    return None


def _kept(job: dict[str, Any], new: list[ModelMessage], status: str) -> list[ModelMessage]:
    """What a turn adds to the conversation the model sees.

    A finished turn adds its messages as they are. A turn that gave no
    finished reply still adds everything it did: the customer's message, the
    tool calls and results, any part of a reply. Then a note says why it
    ended, so the next turn does not mistake a half reply for a whole one. A
    tool call left without a result is closed by the library before the
    history next goes to a model.
    """
    kept = [message for message in new if message.parts]
    if status == "completed":
        return kept
    asked = any(isinstance(part, UserPromptPart) and part.content == job["text"] for message in kept for part in message.parts)
    if not asked:  # stopped before the first model call: the message itself must not be lost
        kept.insert(0, ModelRequest(parts=[UserPromptPart(job["text"])]))
    kept.append(ModelRequest(parts=[UserPromptPart(statements.automated(WHY_NO_REPLY[status]))]))
    return kept
