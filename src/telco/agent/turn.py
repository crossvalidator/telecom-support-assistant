"""agent_turn: one turn of the conversation, as a DBOS workflow.

A turn is one message in, as many model calls and tool calls as the agent
needs, and one reply recorded:

    begin_turn            queued -> running; load what was said before, and decide what of it the model is sent
    the agent             model calls and tool calls, each a saved step; or, if the conversation is too long to
                          send to a model at all, no model call and a handoff to a person
    finish_turn           save the reply and the new messages; running -> completed
    consider_compaction   if the conversation has grown long, ask for a summary of its older turns

A long conversation is not sent whole. Its older turns are sent as one summary
(``context/compaction.py``) and old tool results as short markers
(``context/elision.py``). Both change only what the model is sent: the saved
messages stay whole. The summary is written by a job of its own, which no
turn waits for.

The reply that is saved is everything the customer was shown during the turn:
every piece of text the model wrote, in order, not only its last answer.

Between turns nothing runs. A conversation can last for days as rows in
Postgres, and any worker can run its next turn.

How this survives a crash: every model call and every tool is a step, so its
answer is saved. A restarted worker runs this function again from the top and
reads each saved answer back instead of calling the model or the tool again.

Interrupting: the customer may stop a turn at any moment. The request is a
timestamp on the turn's row, and the worker is told of it by a signal. A
reply that is streaming, or a model that has not answered yet, stops at once.
The turn also reads the row before every model call, in case the signal was
lost. Nothing it had done is thrown away: the tool results, and the part of the reply already
written, stay in the conversation, followed by a note that the turn was
interrupted. The next message carries on from there.

Time: a turn has ``TURN_MAX_SECONDS`` from the moment it starts, and one
attempt at a model call has ``MODEL_TIMEOUT_SECONDS``. Both are enforced on
the same waits an interrupt ends, so a model that stops answering cannot hold
a turn open. An attempt that runs out is tried again; a turn that runs out
ends as ``stopped``, keeping what it had done, as an interrupted one does.

What the model cannot do here: tools run one at a time; the customer comes
from the conversation row; a payment is only ever *started* by a tool, and
its outcome is only ever *read* from the database.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, AsyncIterable, AsyncIterator

from dbos import DBOS, SetEnqueueOptions, SetWorkflowID
from dbos._error import DBOSQueueDeduplicatedError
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
    RetryFeedbackPart,
    TextPart,
    TextPartDelta,
    ToolCallPart,
    UserPromptPart,
)
from pydantic_ai.models import StreamedResponse
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.usage import RunUsage, UsageLimits

from .. import conversations, events, jobs, signals
from ..config import SCRIPTED_MODEL, settings
from ..context import compaction as compactions
from ..context import replacements, summaries
from ..context.compacting import compact_conversation
from ..context.compaction import Compaction
from ..context.elision import Elision, Limits, measured
from ..observability import logs
from ..runtime import COMPACTIONS_QUEUE
from . import citations, fake_model, instructions, statements
from . import summary as agent_summary
from .elision_rules import RULES
from .tools import TRANSFER_MESSAGE, Deps, record_transfer, tools, transfer_to_human_agents

log = logging.getLogger("telco.agent")

class LimitReached(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


# Marks a model answer that was cut short because the customer interrupted. It is saved with the
# answer, so a re-run of the workflow reads the same mark and stops at the same place.
INTERRUPTED = "interrupted_by_customer"
# Marks a model answer that was cut short because the turn ran out of time. Saved with the answer in the same way.
TIMED_OUT = "turn_time_limit_reached"

# What the model is told, at the end of a turn that gave no finished reply, so the next turn knows why.
WHY_NO_REPLY = {
    "cancelled": "The user interrupted the previous turn. Anything written of the reply before that is above; the rest was never sent.",
    "stopped": "The previous turn was stopped before a reply because it reached a limit on its work.",
    "failed": "The previous turn ended with an internal error before a reply.",
}


# Why a turn was handed to a person without a model call, as the handoff records it and as the next turn's model is told.
TOO_LONG = "The conversation is too long to continue here."

# ---------------------------------------------------------------- steps


# How many times the step that begins a turn is tried. It only reads, and marks the turn as running once, so it is safe to run again.
BEGIN_ATTEMPTS = 5


@DBOS.step(name="begin_turn", retries_allowed=True, max_attempts=BEGIN_ATTEMPTS, interval_seconds=0.5, backoff_rate=2.0)
async def begin_turn(job: dict[str, Any]) -> dict[str, Any]:
    """Mark the turn as running and load what the model is to be sent.

    The result holds the whole saved conversation, the summary this turn is
    sent in place of its older turns, and the replacements in force. It does
    not hold the shortened conversation itself. A re-run of the workflow
    reads this result back, so it builds the same messages for the model as
    the first run did, whatever has been saved since.

    The summary is chosen once: the newest finished one is saved on the
    turn's row as the turn moves from queued to running, and what is used is
    what the row says. If this step runs a second time, a summary finished in
    between is not picked up.

    The step is tried several times, so a database that does not answer for
    a moment does not cost the customer their reply.
    """
    conversation_id, turn_id = job["conversation_id"], job["turn_id"]
    status = DBOS.step_status
    newest = await newest_summary(conversation_id, last_attempt=status is None or (status.current_attempt or 0) >= BEGIN_ATTEMPTS - 1)
    row = await conversations.begin_turn(turn_id, model_name(), newest["decision_id"] if newest else None)
    if row is None:
        return {"outcome": "not_runnable"}
    summary = await summaries.get(str(row["compaction_id"])) if row["compaction_id"] else None
    history = await conversations.history(conversation_id)
    _, recent = Compaction.view(history, summary)

    # The size is the provider's count from the last model call. That call was made in some earlier turn, and the
    # count describes what that turn was sent. If it was sent the same summary as this one, the count holds for this
    # turn too. If not, this is the first turn on a new summary: the conversation has just been shortened, the count
    # is of something much larger, and no size check is made. This turn's own calls give the next turn its count.
    size, counted = measured(history)
    sent_then = next((turn["compaction_id"] for turn in history if turn["turn_id"] == counted), None)
    await events.from_step(conversation_id, "turn_start", {"turn_id": turn_id, "origin": job["origin"], "text": job["text"]})
    sent = {key: summary[key] for key in ("decision_id", "through_turn_id", "summary")} if summary else None
    if counted is not None and sent_then != (summary["decision_id"] if summary else None):
        log.info("first turn on a new summary: no size check", extra={"compaction_id": summary["decision_id"] if summary else None})
        replaced = await replacements.of(conversation_id)
    elif compaction.too_long(size):
        # Summaries have not kept the conversation small enough to send. No model is called: see ``_hand_off``.
        log.error("conversation too long for a turn", extra={"tokens": size, "handoff_tokens": compaction.limits.handoff_tokens})
        return {"outcome": "too_long", "tokens": size, "compaction": sent}
    else:
        replaced = await shorten(conversation_id, turn_id, recent, size)

    return {"outcome": "started", "history": history, "replacements": replaced, "compaction": sent}


async def newest_summary(conversation_id: str, *, last_attempt: bool) -> dict[str, Any] | None:
    """The conversation's newest finished summary, for a turn that is about to begin.

    A summary is never a reason for a turn to fail. If reading it raises, the
    step is tried again. If it still raises on the last attempt, the turn
    begins with no summary and is sent the whole conversation: the error is
    logged, and the turn's row says that no summary was sent.
    """
    try:
        return await summaries.newest(conversation_id)
    except Exception as error:
        if not last_attempt:
            raise
        log.error("reading the summary failed; the turn is sent the whole conversation", extra={"error": f"{type(error).__name__}: {error}"}, exc_info=True)
        return None


async def shorten(conversation_id: str, turn_id: str, turns: list[dict[str, Any]], size: int | None = None) -> list[dict[str, Any]]:
    """The replacements in force for this turn, after deciding whether the conversation needs more of them.

    ``turns`` are the turns the model is sent whole, and ``size`` the
    conversation's size in tokens: by default, the provider's count from the
    last model call in ``turns``.

    Once the conversation has reached its size limit, a decision is taken and
    saved, with any results it replaces. Under the limit nothing is written.

    Shortening is never a reason for a turn to fail. If deciding or saving
    raises, the turn goes on with the replacements already on record, and the
    next turn decides again.
    """
    saved = await replacements.of(conversation_id)
    try:
        decision = elision.plan(turns, saved, measured(turns)[0] if size is None else size)
        if decision is None:
            return saved
        recorded = await replacements.record(conversation_id=conversation_id, turn_id=turn_id, decision=decision, settings=elision.settings())
    except Exception as error:
        log.error("shortening the conversation failed; the turn goes on", extra={"error": f"{type(error).__name__}: {error}"}, exc_info=True)
        return saved
    if recorded:
        log.info(
            "context decision",
            extra={
                "outcome": decision["outcome"], "tokens_at_trigger": decision["tokens_at_trigger"],
                "results_replaced": len(decision["replacements"]), "tokens_freed": decision["tokens_freed"],
            },
        )  # fmt: skip
    # Read back, not taken from the decision: if this step is running a second time, what counts is what the first run saved.
    return await replacements.of(conversation_id)


@DBOS.step(name="progress")
async def progress(turn_id: str) -> dict[str, Any]:
    """How long the turn has run and whether it was asked to stop. A step, so a re-run of the workflow sees what it saw the first time."""
    return await conversations.progress(turn_id)


@DBOS.step(name="finish_turn", retries_allowed=True, max_attempts=5, interval_seconds=0.5, backoff_rate=2.0)
async def finish_turn(job: dict[str, Any], ended: dict[str, Any], messages: list[Any]) -> dict[str, Any]:
    """Save the reply and the messages in one transaction, then tell whoever is watching."""
    turn_id, conversation_id = job["turn_id"], job["conversation_id"]
    await conversations.finish_turn(
        turn_id=turn_id, conversation_id=conversation_id, status=ended["status"], reason=ended["reason"],
        reply=ended["reply"], references=ended["references"], messages=messages, usage=ended["usage"],
    )  # fmt: skip
    result = {"turn_id": turn_id, "origin": job["origin"], **ended}
    log.info("turn ended", extra={"status": ended["status"], "reason": ended["reason"], **ended["usage"]})
    await events.from_step(conversation_id, "turn_end", result)
    return result


@DBOS.step(name="consider_compaction")
async def consider_compaction(job: dict[str, Any], sent: dict[str, Any] | None, too_long: int | None = None) -> dict[str, Any]:
    """Whether the turn that just ended leaves the conversation long enough to ask for a summary, and the job if so.

    ``sent`` is the summary this turn was sent, or ``None``. The result is
    ``{"outcome": "wanted", "job": ...}`` or ``{"outcome": "nothing", "why": ...}``.

    The size is the provider's count from this turn's own last model call. A
    turn that made no model call measured nothing, and asks for nothing.

    The one exception is a turn that was handed to a person because the
    conversation was too long to send. ``too_long`` is then the size that
    stopped it, and that size is used: a summary is what would let the
    conversation carry on, so each such turn asks for one.

    Nothing is asked for either when a newer summary than ``sent`` has been
    finished: that one was written while this turn ran, no turn has been sent
    it yet, and the size just measured is of the conversation without it.
    """
    conversation_id, turn_id = job["conversation_id"], job["turn_id"]
    history = await conversations.history(conversation_id)
    size, counted = measured(history)
    if too_long is not None:
        size = too_long
    elif counted != turn_id:
        return {"outcome": "nothing", "why": "no_model_call_in_this_turn"}
    plan = compaction.plan(history, sent, size)
    if plan is None:
        return {"outcome": "nothing", "why": "not_needed", "tokens": size}
    newest = await summaries.newest(conversation_id)
    if (newest["decision_id"] if newest else None) != (sent["decision_id"] if sent else None):
        return {"outcome": "nothing", "why": "a_newer_summary_is_not_in_use_yet", "tokens": size}
    return {
        "outcome": "wanted",
        "job": jobs.compact_conversation(
            conversation_id=conversation_id, turn_id=turn_id, through_turn_id=plan["through_turn_id"],
            previous_compaction_id=sent["decision_id"] if sent else None, tokens_at_trigger=plan["tokens_at_trigger"],
            summary=agent_summary.NAME, settings=compaction.settings(),
        ),
    }  # fmt: skip


async def ask_for_summary(job: dict[str, Any], sent: dict[str, Any] | None, too_long: int | None = None) -> None:
    """After a turn has ended: put a summary job on its queue if the conversation has grown long enough.

    The customer already has the reply, and no turn waits for the job. One
    conversation has at most one unfinished job: it is queued under the
    conversation's ID, and DBOS refuses a second while the first is queued or
    running. That refusal means a summary is already on its way.

    Asking is never a reason for a turn to fail. If anything here raises, it
    is logged, and the next turn to end asks again.
    """
    try:
        considered = await consider_compaction(job, sent, too_long)
        if considered["outcome"] != "wanted":
            return
        wanted = considered["job"]
        asked = {"through_turn_id": wanted["through_turn_id"], "tokens_at_trigger": wanted["tokens_at_trigger"]}
        try:
            # Run from the workflow, not from a step, so that DBOS saves the outcome, refusal included, and a re-run
            # of this workflow reads it back instead of queueing again.
            with SetWorkflowID(summaries.decision_id(job["turn_id"])), SetEnqueueOptions(deduplication_id=job["conversation_id"]):
                await DBOS.enqueue_workflow_async(COMPACTIONS_QUEUE, compact_conversation, wanted)
        except DBOSQueueDeduplicatedError:
            log.info("no summary asked for: one is already on its way", extra=asked)
            return
        log.info("summary asked for", extra=asked)
    except Exception as error:
        log.error("asking for a summary failed; the turn has ended as it would have", extra={"error": f"{type(error).__name__}: {error}"}, exc_info=True)


# ---------------------------------------------------------------- limits


@dataclass
class Guard(AbstractCapability[Deps]):
    """The points where a turn is stopped: before every model call, and after one that was cut short.

    Both decisions are read from saved step results (``progress``, and the
    mark on the model's answer), never from the clock or the database
    directly, so a re-run of the workflow stops at exactly the same place.

    It also tells the model call that follows when the turn's time is up.
    That moment is the turn's start plus the limit, so it is the same on a
    re-run, however long the worker was away.
    """

    async def before_model_request(self, ctx: RunContext[Deps], request_context: Any) -> Any:
        now = await progress(ctx.deps.turn_id)
        running = _running.get(ctx.deps.turn_id)
        if running is not None and now.get("started") is not None:
            running.ends_at = now["started"] + settings.turn_max_seconds
        if now["cancel"]:
            ctx.cancel()  # ends the run with RunCancelled, keeping everything done so far
        elif now["seconds"] > settings.turn_max_seconds:
            raise LimitReached("time_limit")
        return request_context

    async def after_model_request(self, ctx: RunContext[Deps], *, request_context: Any, response: ModelResponse) -> ModelResponse:
        marks = response.metadata or {}
        if marks.get(INTERRUPTED) or marks.get(TIMED_OUT):
            ctx.cancel()  # which of the two it was is read from the mark when the run has ended
        return response


@dataclass
class Running:
    """What a model call needs to know about the turn it belongs to, while this process runs that turn."""

    stop: asyncio.Event = field(default_factory=asyncio.Event)  # set when the customer asks the turn to stop
    ends_at: float | None = None  # when the turn's time is up, in seconds since 1970; set before its first model call
    # Every section a search returned in earlier turns, by marker, from the whole saved conversation. The model may
    # have been sent some of those results as markers without their text; a reference to them is still checked and linked.
    sections: dict[str, dict[str, Any]] = field(default_factory=dict)


# The turns this process is running. Private to the process: the request to stop and the turn's start are
# on the turn's row, and this is only how a model call in progress is woken to act on them.
_running: dict[str, Running] = {}


async def watch_for_stops() -> None:
    """Set a turn's stop event when the API signals that the turn was asked to stop. Runs for the worker's life."""

    async def catch_up() -> None:
        # Signals sent while this worker was off the channel are gone. The rows say what they said.
        for turn_id in await conversations.cancel_requested_among(list(_running)):
            _stop(turn_id)

    async for signal in signals.receive(joined=catch_up):
        if signal["type"] == "cancel_turn":
            _stop(signal["turn_id"])


def _stop(turn_id: str) -> None:
    running = _running.get(turn_id)  # absent when another worker has the turn, or none has started it yet
    if running is not None and not running.stop.is_set():
        running.stop.set()
        log.info("told to stop", extra={"turn_id": turn_id})


class _Stopped(Exception):
    """The turn was asked to stop while the block inside ``_unless`` was waiting."""


class _Late(Exception):
    """The time allowed ran out while the block inside ``_unless`` was waiting."""


class AttemptTooLong(Exception):
    """One attempt at a model call used up its time. Raised inside the model-call step, which is then tried again."""


@asynccontextmanager
async def _unless(stop: asyncio.Event, by: float) -> AsyncIterator[None]:
    """Run the block, but leave it with ``_Stopped`` the moment ``stop`` is set, or with ``_Late`` at the time ``by``.

    This is ``asyncio.timeout`` with an event beside the deadline, and it is
    built on it: the wait inside the block is interrupted where it is, in
    this task, and nothing outside the block sees a cancellation. ``by`` is a
    time on the event loop's clock. When both happen at once, the request to
    stop is the one reported.
    """
    if stop.is_set():
        raise _Stopped
    loop = asyncio.get_running_loop()
    if loop.time() >= by:
        raise _Late
    scope = asyncio.timeout_at(by)

    def leave(waiter: asyncio.Future[Any]) -> None:
        if not waiter.cancelled():
            try:
                scope.reschedule(loop.time())  # a deadline of "now"
            except RuntimeError:  # the block ended in the same moment
                pass

    try:
        async with scope:
            waiter = asyncio.ensure_future(stop.wait())
            waiter.add_done_callback(leave)
            try:
                yield
            finally:
                waiter.cancel()
    except TimeoutError:
        if not scope.expired():  # some other timeout, the model's own for example
            raise
        raise (_Stopped if stop.is_set() else _Late) from None


@dataclass
class Unanswered(StreamedResponse):
    """The answer of a model that was stopped before it sent anything: empty, and marked with why."""

    _model_name: str
    _timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    mark: str = INTERRUPTED

    def __post_init__(self) -> None:
        self.metadata = {self.mark: True}

    async def _get_event_iterator(self) -> AsyncIterator[Any]:
        return
        yield  # an async generator with nothing in it

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def provider_name(self) -> None:
        return None

    @property
    def provider_url(self) -> None:
        return None

    @property
    def timestamp(self) -> datetime:
        return self._timestamp


class Interruptible(WrapperModel):
    """Any model, whose answer stops when the turn is asked to stop or its time runs out.

    This runs inside the model-call step. Every wait on the model, for its
    answer to begin and then for each piece of it, ends the moment the turn's
    stop event is set or the turn's time is up, also when the model has sent
    nothing. The answer so far is then marked with which of the two it was,
    so the step saves a short answer instead of failing and is not retried.

    One attempt has a time limit of its own, measured from when it starts to
    its last piece. An attempt that reaches it fails with ``AttemptTooLong``,
    and the step tries again, inside the time the turn has left.
    """

    @asynccontextmanager
    async def request_stream(self, messages: Any, model_settings: Any, model_request_parameters: Any, run_context: Any = None) -> AsyncIterator[StreamedResponse]:
        # The step runs in the workflow's task, so the turn ID bound for logging is the one in progress.
        turn_id = logs.bound().get("turn_id")
        running = _running.get(turn_id) if turn_id is not None else None
        if running is None:  # not a turn this process is running: nothing can ask it to stop
            async with super().request_stream(messages, model_settings, model_request_parameters, run_context) as stream:
                yield stream
            return

        stop = running.stop
        clock = asyncio.get_running_loop().time
        attempt_ends = clock() + settings.model_timeout_seconds
        # The turn's end is a time of day, the same in every process. Here it is put on this event loop's clock.
        turn_ends = clock() + (running.ends_at - time.time()) if running.ends_at is not None else float("inf")
        by = min(attempt_ends, turn_ends)

        def late() -> None:
            """The wait ran out of time. Returns if that was the turn's time; an attempt's fails the step."""
            if turn_ends > attempt_ends:
                log.warning("model call abandoned: the attempt took too long", extra={"seconds": settings.model_timeout_seconds})
                raise AttemptTooLong(f"no complete answer from the model in {settings.model_timeout_seconds:g} seconds")
            log.warning("model call ended: the turn's time is up", extra={"seconds": settings.turn_max_seconds})

        async with AsyncExitStack() as opened:
            try:
                async with _unless(stop, by):
                    stream = await opened.enter_async_context(super().request_stream(messages, model_settings, model_request_parameters, run_context))
            except _Stopped:
                log.info("model interrupted by the customer before it answered")
                yield Unanswered(model_request_parameters, self.model_name)
                return
            except _Late:
                late()
                yield Unanswered(model_request_parameters, self.model_name, mark=TIMED_OUT)
                return

            pieces = stream._get_event_iterator  # the one place this file leans on the library's internals

            def cut_short(mark: str) -> None:
                stream.metadata = {**(stream.metadata or {}), mark: True}

            async def until_cut_short() -> AsyncIterator[Any]:
                source = pieces().__aiter__()
                while True:
                    try:
                        async with _unless(stop, by):
                            event = await anext(source)
                    except StopAsyncIteration:
                        break
                    except _Stopped:
                        log.info("model answer interrupted by the customer")
                        cut_short(INTERRUPTED)
                        return
                    except _Late:
                        late()
                        cut_short(TIMED_OUT)
                        return
                    yield event
                # The answer is complete. One last look, at the event and at the row itself: an answer that
                # asks for a tool must not start that tool after the customer said stop, even if the signal
                # was lost.
                if stop.is_set() or await conversations.cancel_requested(turn_id):
                    log.info("model answer interrupted by the customer")
                    cut_short(INTERRUPTED)

            stream._get_event_iterator = until_cut_short  # type: ignore[method-assign]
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
    links = citations.LinkStream(_sections(ctx))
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
    return SCRIPTED_MODEL if settings.model_agent == "fake" else settings.model_agent


def build_elision() -> Elision:
    """This agent's elision, from its table of rules and the settings. See ``context/elision.py``."""
    switched_on = settings.elision_tools.strip()
    return Elision(
        RULES,
        limits=Limits.for_model(json.loads(settings.elision_limits), model_name()),
        characters_per_token=settings.elision_characters_per_token,
        keep_recent_results=settings.elision_keep_recent_results,
        min_result_characters=settings.elision_min_result_characters,
        tools=None if switched_on == "all" else frozenset(name.strip() for name in switched_on.split(",") if name.strip()),
    )


elision = build_elision()


def build_compaction() -> Compaction:
    """This agent's compaction, from the settings. See ``context/compaction.py``. What its summaries hold is in ``summary.py``."""
    return Compaction(
        limits=compactions.Limits.for_model(json.loads(settings.compaction_limits), model_name()),
        keep_recent_turns=settings.compaction_keep_recent_turns,
    )


compaction = build_compaction()


def _sections(ctx: RunContext[Deps]) -> dict[str, dict[str, Any]]:
    """Every section a search has returned in this conversation: in earlier turns, as saved, and in this turn so far."""
    running = _running.get(ctx.deps.turn_id)
    return {**(running.sections if running is not None else {}), **citations.sections_in(ctx.messages)}


try:
    assistant = Agent(
        build_model(),
        name="support_agent",
        deps_type=Deps,
        # Plain text, or a transfer. Calling transfer_to_human_agents ends the run and its fixed message is the reply.
        output_type=[str, ToolOutput(transfer_to_human_agents, name="transfer_to_human_agents")],
        # The same text for every customer and every turn, so a provider can cache it along with the tools.
        instructions=instructions.render(),
        toolsets=[tools],
        retries={"tools": 1, "output": settings.reply_max_retries},
        # cache: the library marks the tools, the static instructions and the growing conversation for the
        # provider's prompt cache (explicit breakpoints for Anthropic; OpenAI caches long prompts itself).
        # timeout is the provider client's own, and limits only the wait for each piece of an answer; the limit
        # on a whole attempt is in Interruptible. max_retries: the client makes no retries of its own, because
        # the model-call step is what retries.
        model_settings={"timeout": settings.model_timeout_seconds, "max_retries": 0, "cache": True},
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


@assistant.output_validator
async def check_references(ctx: RunContext[Deps], reply: str) -> str:
    """A reply may only cite sections a search returned. Otherwise it goes back to the model."""
    if ctx.tool_name:  # the transfer message, written by code
        return reply
    wrong = citations.problem(reply, _sections(ctx))
    if wrong:
        log.warning("reply sent back to the model", extra={"why": wrong[:80]})
        raise ModelRetry(wrong)
    return reply


# ---------------------------------------------------------------- workflow


@DBOS.workflow(name="agent_turn")
async def agent_turn(job: dict[str, Any]) -> dict[str, Any]:
    """``job``: see ``jobs.agent_turn``. Returns the turn's status, reason, reply and references."""
    with logs.bind(conversation_id=job["conversation_id"], turn_id=job["turn_id"], workflow_id=DBOS.workflow_id):
        _running[job["turn_id"]] = Running()  # before the first look at the row, so no request falls between the two
        try:
            started = await begin_turn(job)
            if started["outcome"] == "too_long":
                ended = await _hand_off(job)
                await ask_for_summary(job, started.get("compaction"), started["tokens"])
                return ended
            if started["outcome"] != "started":
                return started  # the turn does not exist or has already ended; nothing to do
            ended = await _run(job, started)
            await ask_for_summary(job, started.get("compaction"))
            return ended
        finally:
            _running.pop(job["turn_id"], None)


async def _hand_off(job: dict[str, Any]) -> dict[str, Any]:
    """End a turn whose conversation is too long to send: no model call, a handoff to a person, the fixed transfer message.

    The customer's message is saved, with a note of what happened. No model
    answered, so the conversation's size is still the one that led here, and
    every later turn ends the same way until a summary is finished: the next
    turn is then sent that summary and runs as usual. The workflow asks for
    one after each such turn.
    """
    await record_transfer(job["conversation_id"], job["turn_id"], TOO_LONG)
    ended = {
        "status": "stopped", "reason": "conversation_too_long", "reply": TRANSFER_MESSAGE, "references": [],
        "usage": {"model_calls": 0, "tool_calls": 0, "input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "cache_write_tokens": 0},
    }  # fmt: skip
    said = [
        ModelRequest(parts=[UserPromptPart(job["text"])]),
        ModelRequest(parts=[UserPromptPart(statements.automated(f"{TOO_LONG} The user was transferred to a human agent and no reply was written."))]),
    ]
    return await finish_turn(job, ended, ModelMessagesTypeAdapter.dump_python(said, mode="json"))


async def _run(job: dict[str, Any], started: dict[str, Any]) -> dict[str, Any]:
    deps = Deps(conversation_id=job["conversation_id"], turn_id=job["turn_id"])
    turns, replaced, summary = _loaded(started)
    # What the model is sent: the summary of the older turns, if there is one, then the turns after them, with each
    # replaced tool result as its marker.
    summarised, recent = Compaction.view(turns, summary)
    history = ModelMessagesTypeAdapter.validate_python(([summarised] if summarised else []) + Elision.view(recent, replaced))
    # References are checked and linked against the whole saved conversation, not against what the model is sent.
    shortened = bool(replaced) or summarised is not None
    whole = ModelMessagesTypeAdapter.validate_python([message for turn in turns for message in turn["messages"]]) if shortened else history
    earlier = citations.sections_in(whole)
    if (running := _running.get(job["turn_id"])) is not None:
        running.sections = earlier
    usage = RunUsage()
    ended: dict[str, Any] = {"status": "completed", "reason": None, "reply": None, "references": []}
    closing: str | None = None  # a message written by code that ends the reply: the transfer message
    with capture_run_messages() as seen:
        try:
            result = await assistant.run(
                job["text"],
                deps=deps,
                message_history=history,
                usage=usage,
                usage_limits=UsageLimits(request_limit=settings.turn_max_model_calls, tool_calls_limit=settings.turn_max_tool_calls),
            )
            seen = result.all_messages()
            closing = result.output if _transferred(seen[_own(seen, history) :]) else None
        except RunCancelled as stop:
            seen = stop.all_messages()
            if _timed_out(seen[_own(seen, history) :]):
                ended.update(status="stopped", reason="time_limit")
            else:
                ended.update(status="cancelled", reason="cancel_requested")
        except LimitReached as stop:
            ended.update(status="stopped", reason=stop.reason)
        except UsageLimitExceeded as stop:
            ended.update(status="stopped", reason="max_tool_calls" if "tool_calls_limit" in str(stop) else "max_model_calls")
        except Exception as error:
            log.error("turn failed", extra={"error": f"{type(error).__name__}: {error}"}, exc_info=True)
            ended.update(status="failed", reason="agent_error")

    start = _own(seen, history)
    new = _kept(job, seen[start:], ended["status"])
    ended["reply"], ended["references"] = _shown(seen, start, closing, earlier)
    ended["usage"] = {
        "model_calls": usage.requests, "tool_calls": usage.tool_calls, "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens, "cache_read_tokens": usage.cache_read_tokens,
        "cache_write_tokens": usage.cache_write_tokens,
    }  # fmt: skip
    return await finish_turn(job, ended, ModelMessagesTypeAdapter.dump_python(new, mode="json"))


def _loaded(started: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any] | None]:
    """The saved conversation, by turn, the replacements in force and the summary sent, from the result of ``begin_turn``.

    A turn that began on an earlier version has a result of an older shape:
    no summary, and before that the messages in one list and no replacements.
    It is read as it was meant, so a deploy does not strand it.
    """
    turns = started["history"]
    if turns and "messages" not in turns[0]:
        turns = [{"turn_id": "", "messages": turns}]
    return turns, started.get("replacements", []), started.get("compaction")


def _own(seen: list[ModelMessage], history: list[ModelMessage]) -> int:
    """Where this turn's own messages begin in ``seen``.

    Not ``len(history)``: the library joins requests that follow one another
    in a history, as they do after a turn that ended with no answer, so the
    history can come back shorter than it went in. What tells the turn's
    messages apart is the run they belong to: every message the library adds
    carries this run's ID, and no earlier message does.
    """
    earlier = {message.run_id for message in history}
    return next((at for at, message in enumerate(seen) if message.run_id is not None and message.run_id not in earlier), len(seen))


def _shown(
    messages: list[ModelMessage], start: int, closing: str | None, earlier: dict[str, dict[str, Any]]
) -> tuple[str | None, list[dict[str, Any]]]:
    """The turn's reply as the customer was shown it, and the sections it cites.

    The turn's messages begin at ``start``. The reply is every piece of text
    the model wrote in them, in order, with a blank line between pieces, and
    then ``closing`` if the turn ended on a message written by code. This
    holds for every way a turn can end: text shown before an interrupt, a
    limit or a failure is saved too.

    A reply that was sent back to the model is left out, because the customer
    was told to disregard it. Each piece gets the links the live stream gave
    it: those of the sections a search had returned before it was written.
    ``earlier`` holds the sections of earlier turns, from the saved
    conversation: ``messages`` may hold some of those results as markers.
    """
    sections: dict[str, dict[str, Any]] = dict(earlier)
    pieces: list[str] = []
    cited: dict[str, dict[str, Any]] = {}
    for at, message in enumerate(messages):
        if at >= start and isinstance(message, ModelResponse) and not _sent_back(messages, at):
            text = "".join(part.content for part in message.parts if isinstance(part, TextPart))
            if text:
                pieces.append(citations.render(text, sections))
                for reference in citations.references(text, sections):
                    cited.setdefault(reference["ref"], reference)
        sections.update(citations.sections_in([message]))
    if closing:
        pieces.append(closing)
    return "\n\n".join(pieces) or None, list(cited.values())


def _sent_back(messages: list[ModelMessage], at: int) -> bool:
    """Whether the answer at ``at`` was refused by ``check_references``: the next message tells the model why."""
    following = messages[at + 1] if at + 1 < len(messages) else None
    return isinstance(following, ModelRequest) and any(isinstance(part, RetryFeedbackPart) for part in following.parts)


def _timed_out(new: list[ModelMessage]) -> bool:
    """Whether a model answer of this turn was cut short because the turn's time was up."""
    return any(isinstance(message, ModelResponse) and (message.metadata or {}).get(TIMED_OUT) for message in new)


def _transferred(new: list[ModelMessage]) -> bool:
    """Whether the model ended this turn by calling the transfer tool, whose fixed message is then the last thing said."""
    name = transfer_to_human_agents.__name__
    return any(isinstance(part, ToolCallPart) and part.tool_name == name for message in new if isinstance(message, ModelResponse) for part in message.parts)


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
