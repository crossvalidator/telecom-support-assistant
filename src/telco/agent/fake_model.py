"""A scripted stand-in for a real model. Free, instant and the same every time.

With ``MODEL_AGENT=fake`` (the default) the agent answers from the rules below
instead of calling a provider. The tests and the demos use it, so nothing
costs money unless a real model is configured on purpose.

It plays the journeys a sensible model would: ask who the customer is, read
the account, search the manual and cite it, start a payment and report its
outcome, transfer to a person. It reads tool results and never invents a fact.

It is not a judge of how a real model behaves. That is what evals are for.

Words that make it misbehave, for failure tests:

    flaky      the first attempt of the model call dies mid-sentence
    slow       the answer takes FAKE_SLOW_SECONDS to start
    silent     the model says nothing for ten times FAKE_SLOW_SECONDS, as a stalled provider does
    hiccup     the same, but only on the first attempt of the model call
    stall      the reply after a payment request was started takes FAKE_SLOW_SECONDS
    drip       a long reply, one word at a time, taking FAKE_SLOW_SECONDS in all
    loop       it calls the same tool for ever
    badcite    its first reply cites a section no search returned
    nocite     its reply after a search cites nothing
    narrate    it writes a sentence and calls a tool in the same answer, as real models often do

And two that make it report what it was sent, for tests of a shortened conversation:

    recount    it says how many tool results it was sent whole and how many as markers; if it was sent a summary
               of older turns, also what that summary says it covers and how many customer messages came after it
    recall S12 it cites that section without searching again, as a model does from an earlier result

It reports the size of what it was sent, in tokens, as a provider does: the
length of the messages' content divided by ``ELISION_CHARACTERS_PER_TOKEN``.

When it is sent a summary in place of older turns, it reads who the customer
is from the summary, as a model would.

It also stands in for the model that writes a summary of a long conversation
(``summariser``). Words in the conversation make that one misbehave:

    summary-fails    its answer never fits the summary's fields
    summary-breaks   the call raises, as a provider that is down does
    summary-slow     the answer takes FAKE_SLOW_SECONDS
"""

from __future__ import annotations

import asyncio
import json
import re
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

from dbos import DBOS
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models import StreamedResponse
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from ..config import SCRIPTED_MODEL, settings
from ..context.compaction import PREFACE
from .statements import MARKER

RETRY_FEEDBACK = "<pyai:retry_feedback>"

CUSTOMER_ID = re.compile(r"\b(C\d{4})\b", re.IGNORECASE)
PHONE = re.compile(r"\b(\d{3}[-. ]\d{3}[-. ]\d{4})\b")
BORN = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
NAME = re.compile(r"\b(?:[Ii] am|[Ii]'m|[Mm]y name is|[Tt]his is)\s+([A-Z][a-z]+(?:\s+[A-Z][a-z]+)+)")

INTENTS = [
    # Asking for a person, or for an action this version does not offer: both end in a transfer.
    ("human", r"\b(human|real person|representative|supervisor|change the plan|change my plan|lift the suspension|refuel|enable roaming)\b"),
    ("profile", r"\b(my account|my profile|my address|email on file|payment methods?)\b"),
    ("pay", r"\b(pay|payment|overdue|settle)\b"),
    ("plans", r"\b(plans on offer|what plans|other plans|available plans)\b"),
    ("bills", r"\b(bills?|invoice|balance|owe)\b"),
    ("lines", r"\b(plan|lines?|data usage|data left|how much data|contract|roaming enabled)\b"),
    ("manual", r"\b(look up|internet|mobile data|data|mms|picture message|signal|no service|slow|roaming|airplane|sim|apn|wi-?fi|vpn|network)\b"),
]  # fmt: skip
NEEDS_CUSTOMER = {"pay", "bills", "lines", "profile", "manual"}  # the policy: identify first, also for technical support

Out = AsyncIterator[str | dict[int, DeltaToolCall]]


def call(tool: str, **args: Any) -> dict[int, DeltaToolCall]:
    return {0: DeltaToolCall(name=tool, json_args=json.dumps(args))}


def intent_of(text: str) -> str | None:
    lowered = text.lower()
    return next((name for name, pattern in INTENTS if re.search(pattern, lowered)), None)


def identifiers(text: str) -> dict[str, str] | None:
    """What the customer gave to be identified by, if anything."""
    if found := CUSTOMER_ID.search(text):
        return {"customer_id": found.group(1).upper()}
    if found := PHONE.search(text):
        return {"phone_number": found.group(1)}
    name, born = NAME.search(text), BORN.search(text)
    if name and born:
        return {"full_name": name.group(1), "date_of_birth": born.group(1)}
    return None


class Seen:
    """What the conversation holds so far, as the model would read it."""

    def __init__(self, messages: list[ModelMessage]) -> None:
        self.texts: list[str] = []  # what the customer said, oldest first
        self.automated: str | None = None  # the automated message this turn started from, if it did
        self.returns: list[tuple[str, Any]] = []  # tool results since the latest of those
        self.identified = False
        self.rejected = False  # the previous reply in this turn was sent back
        self.summary: dict[str, Any] | None = None  # the summary sent in place of older turns, if one was
        for message in messages:
            for part in message.parts:
                if part.part_kind == "user-prompt" and isinstance(part.content, str):
                    if RETRY_FEEDBACK in part.content:
                        self.rejected = True
                    elif part.content.startswith(PREFACE):  # not something the customer said
                        self.summary = json.loads(part.content[len(PREFACE) :])
                        self.identified = bool(self.summary["customer"]["identified"])
                    elif part.content.startswith(MARKER):
                        self.automated, self.returns, self.rejected = part.content, [], False
                    else:
                        self.automated = None
                        self.texts.append(part.content)
                        self.returns, self.rejected = [], False
                elif part.part_kind == "tool-return":
                    self.returns.append((part.tool_name, part.content))
                    if part.tool_name == "identify_customer" and part.content.get("outcome") in ("identified", "already_identified"):
                        self.identified = True

    @property
    def text(self) -> str:
        return self.texts[-1] if self.texts else ""

    def result(self, tool: str) -> dict[str, Any] | None:
        return next((content for name, content in reversed(self.returns) if name == tool), None)

    def intent(self) -> tuple[str | None, str]:
        """What the customer wants, and the message that said so.

        A message that only answers "who are you?" carries no request of its
        own; the request is the one made before it.
        """
        for text in reversed(self.texts):
            if found := intent_of(text):
                return found, text
            if identifiers(text) is None:
                break
        return None, self.text


def money(amount: float) -> str:
    return f"${amount:,.2f}"


async def agent(messages: list[ModelMessage], info: AgentInfo) -> Out:
    seen = Seen(messages)
    text = "" if seen.automated else seen.text  # a turn started by the system has no words of the customer's to act on
    lowered = text.lower()
    identified = seen.identified  # from the identify_customer result, which stays in the conversation

    if "slow" in lowered and not seen.returns:
        await asyncio.sleep(settings.fake_slow_seconds)
    if "silent" in lowered and not seen.returns:
        await asyncio.sleep(settings.fake_slow_seconds * 10)
    if "hiccup" in lowered and not seen.returns:
        status = DBOS.step_status
        if status is not None and not status.current_attempt:
            await asyncio.sleep(settings.fake_slow_seconds * 10)
    if "stall" in lowered and seen.returns and seen.returns[-1][0] == "send_payment_request":
        await asyncio.sleep(settings.fake_slow_seconds)
    if "flaky" in lowered and not seen.returns:
        status = DBOS.step_status
        if status is not None and not status.current_attempt:
            yield "Let me check that "
            raise ConnectionError("fake model: connection dropped mid-answer")
    if "drip" in lowered:
        words = "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen".split()
        for word in words:
            yield word + " "
            await asyncio.sleep(settings.fake_slow_seconds / len(words))
        return
    if "loop" in lowered:
        if "narrate" in lowered:
            yield "Checking the plans. "
        yield call("get_plans")
        return
    if "recount" in lowered:
        results = [part.content for message in messages for part in message.parts if part.part_kind == "tool-return"]
        markers = sum(1 for content in results if isinstance(content, dict) and content.get("elided") is True)
        yield f"Tool results I was sent whole: {len(results) - markers}. Sent as markers: {markers}."
        if seen.summary is not None:
            yield f" Summary: {seen.summary['current_state']} Customer messages after it: {len(seen.texts)}."
        return
    if recalled := re.search(r"\brecall (S\d+)\b", text):
        yield f"As the manual said earlier [{recalled.group(1)}]."
        return

    # Code tells the agent a payment has ended. The outcome itself is read from the database, not from the notice.
    if seen.automated is not None:
        found = seen.result("get_payment_request")
        if found is None:
            yield call("get_payment_request")
        else:
            for piece in payment_outcome(found):
                yield piece
        return

    intent, asked = seen.intent()
    if intent == "human":
        if "narrate" in lowered:
            yield "I cannot do that here. "
        yield call("transfer_to_human_agents", reason=asked)
        return

    if intent in NEEDS_CUSTOMER and not identified:
        tried = seen.result("identify_customer")
        given = identifiers(text)
        if tried is None and given:
            yield call("identify_customer", **given)
        elif tried is not None and tried.get("outcome") == "too_many_attempts":
            yield call("transfer_to_human_agents", reason="could not be identified")
        elif tried is not None:
            yield "I could not find an account matching that. "
            yield "Please check the phone number, customer ID, or full name and date of birth."
        else:
            yield "I can help with that. First I need to identify you. "
            yield "Please give me your phone number, your customer ID, or your full name and date of birth."
        return

    if intent is None:
        given = identifiers(text)
        if given and not identified and seen.result("identify_customer") is None:
            yield call("identify_customer", **given)
        elif (tried := seen.result("identify_customer")) is not None:
            yield f"Thank you, {tried['full_name']}. How can I help?" if "full_name" in tried else "I could not find an account matching that."
        else:
            yield "I can answer questions about your account, help with a technical problem, or help you pay an overdue bill. "
            yield "What would you like to do?"
        return

    steps = {"pay": pay, "bills": bills, "lines": lines, "plans": plans, "profile": profile, "manual": manual}
    async for piece in steps[intent](seen, asked):
        yield piece


# ---------------------------------------------------------------- journeys


async def lines(seen: Seen, asked: str) -> Out:
    found = seen.result("get_lines")
    if found is None:
        yield call("get_lines")
        return
    yield f"You have {len(found['lines'])} line(s). "
    for line in found["lines"]:
        yield (
            f"{line['phone_number']} is {line['status']} on the {line['plan_name']} "
            f"({line['data_limit_gb']:g} GB, {money(line['price_per_month'])} a month) and has used {line['data_used_gb']:g} GB. "
        )


async def bills(seen: Seen, asked: str) -> Out:
    found = seen.result("get_bills")
    if found is None:
        yield call("get_bills")
        return
    yield f"You have {len(found['bills'])} bill(s). "
    for bill in found["bills"]:
        yield f"{bill['bill_id']} for {bill['period_start']} to {bill['period_end']}: {money(bill['total_due'])}, {bill['status']}. "


async def plans(seen: Seen, asked: str) -> Out:
    found = seen.result("get_plans")
    if found is None:
        yield call("get_plans")
        return
    for plan in found["plans"]:
        yield f"{plan['name']}: {plan['data_limit_gb']:g} GB for {money(plan['price_per_month'])} a month. "


async def profile(seen: Seen, asked: str) -> Out:
    found = seen.result("get_customer")
    if found is None:
        yield call("get_customer")
        return
    customer = found["customer"]
    methods = ", ".join(f"{m['method_type']} ending {m['account_number_last_4']}" for m in customer["payment_methods"])
    yield f"The account is in the name of {customer['full_name']} and is {customer['account_status']}. "
    yield f"Email on file: {customer['email']}. Payment methods on file: {methods or 'none'}."


async def manual(seen: Seen, asked: str) -> Out:
    found = seen.result("search_manual")
    if found is None:
        if "narrate" in asked.lower():
            yield "I'll check the support manual. "
        yield call("search_manual", query=re.sub(r"(?is)^.*?look up:?\s*", "", asked))
        return
    if not found["results"]:
        yield "The support manual does not cover that."
        return
    lowered = asked.lower()
    if "badcite" in lowered and not seen.rejected:
        yield "Restart the phone [S99"
        yield "9]."
        return
    if "nocite" in lowered:
        yield "Restart the phone and try again."
        return
    yield "Here is what the support manual says. "
    for section in found["results"][:2]:
        body = " ".join(section["text"].split())
        first = re.split(r"(?<=[.!?])\s", body, maxsplit=1)[0]
        # The marker is sent in two pieces on purpose: a real model's tokens split it too.
        yield f"{section['heading_path'][-1]}: {first} [{section['ref'][:1]}"
        yield f"{section['ref'][1:]}] "


async def pay(seen: Seen, asked: str) -> Out:
    started = seen.result("send_payment_request")
    if started is not None:
        if started["outcome"] == "created":
            request = started["request"]
            yield f"I have sent you a payment request for bill {request['bill_id']}, for ${request['amount']}. "
            yield "Please approve or decline it. I will confirm once the payment has gone through."
        elif started["reason"] == "another_request_open":
            other = started["open_request"]
            yield f"There is already a payment request open for bill {other['bill_id']} ({other['status']}). "
            yield "Only one bill can be awaiting payment at a time."
        elif started["reason"] == "no_usable_payment_method":
            yield "There is no valid payment method on file, so I cannot send a payment request."
        else:
            yield f"I cannot send a payment request for that bill ({started['reason'].replace('_', ' ')})."
        return
    found = seen.result("get_bills")
    if found is None:
        yield call("get_bills")
        return
    named = re.search(r"\b(B\d{4})\b", asked, re.IGNORECASE)
    if named:
        yield call("send_payment_request", bill_id=named.group(1).upper())
        return
    overdue = [bill for bill in found["bills"] if bill["status"] == "Overdue"]
    waiting = [bill for bill in found["bills"] if bill["status"] == "Awaiting Payment"]
    if overdue:
        yield call("send_payment_request", bill_id=overdue[0]["bill_id"])
    elif waiting:
        yield f"Bill {waiting[0]['bill_id']} already has a payment request waiting for your approval."
    else:
        yield "You have no overdue bill, so there is nothing to pay right now."


def payment_outcome(found: dict[str, Any]) -> list[str]:
    if found["outcome"] != "found":
        return ["I could not find a payment request on this account."]
    request = found["request"]
    bill, status = request["bill_id"], request["status"]
    if status == "paid" and request["bill_status"] == "Paid":
        return [f"The payment of ${request['amount']} went through. ", f"Bill {bill} is now paid."]
    if status == "declined":
        return [f"You declined the payment request, so nothing was charged. Bill {bill} is still overdue."]
    if status == "failed" and request["reason"] == "card_declined":
        return [f"The payment was declined by your payment provider, so nothing was charged. Bill {bill} is still overdue. ", "Would you like me to send a new payment request?"]
    if status == "failed":
        return [f"The payment could not be made and nothing was charged. Bill {bill} is still overdue. ", "Would you like me to send a new payment request?"]
    if status == "needs_attention":
        return ["We could not confirm whether the payment went through. ", "A member of staff will check it. Please do not pay again."]
    if status == "expired":
        return [f"The payment request expired before it was answered. Bill {bill} is still overdue."]
    return [f"The payment request for bill {bill} is {status.replace('_', ' ')}."]


def size(messages: list[ModelMessage]) -> int:
    """What a provider would report as the input of a model call with these messages, in tokens."""
    contents = [getattr(part, "content", None) or getattr(part, "args", None) for message in messages for part in message.parts]
    return int(sum(len(json.dumps(content, default=str)) for content in contents if content) / settings.elision_characters_per_token)


class Scripted(FunctionModel):
    """The scripted model, reporting how much it was sent. The library's own estimate leaves tool results out."""

    @asynccontextmanager
    async def request_stream(self, messages: Any, model_settings: Any, model_request_parameters: Any, run_context: Any = None) -> AsyncIterator[StreamedResponse]:
        async with super().request_stream(messages, model_settings, model_request_parameters, run_context) as stream:
            stream._usage.input_tokens = size(messages)  # the one place this file leans on the library's internals
            yield stream


def build() -> FunctionModel:
    return Scripted(stream_function=agent, model_name=SCRIPTED_MODEL)


# ---------------------------------------------------------------- the model that writes a summary

TURN = re.compile(r"^Turn (\d+)$", re.MULTILINE)
EARLIER = re.compile(r"^Summary of turns 1 to (\d+):$", re.MULTILINE)
IDENTIFIED = re.compile(r"^Result of identify_customer: .*?\b(C\d{4})\b", re.MULTILINE)


async def summariser(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    """A summary in this agent's fields, worked out from the text it is sent and nothing else.

    It says which turns it read and whether the text started from an earlier
    summary. Who the customer is comes from a tool result in those turns, or
    else from the earlier summary.
    """
    # The first thing it was sent. An answer that was not accepted comes back as a later message, asking again.
    text = next(part.content for message in messages for part in message.parts if part.part_kind == "user-prompt")
    if "summary-slow" in text:
        await asyncio.sleep(settings.fake_slow_seconds)
    if "summary-breaks" in text:
        raise RuntimeError("the summarising model could not be reached")
    if "summary-fails" in text:
        return ModelResponse(parts=[TextPart("Here is a summary in my own words.")])
    turns = [int(number) for number in TURN.findall(text)]
    earlier, customer = EARLIER.search(text), IDENTIFIED.search(text)
    # The earlier summary is the line after its heading, as JSON.
    before = json.loads(text[earlier.end() :].lstrip().splitlines()[0])["customer"] if earlier else {"identified": False, "customer_id": None}
    summary = {
        "customer": {"identified": True, "customer_id": customer.group(1)} if customer else {"identified": before["identified"], "customer_id": before.get("customer_id")},
        "established_facts": [{"claim": f"An earlier summary covered turns 1 to {earlier.group(1)}.", "turn": int(earlier.group(1))}] if earlier else [],
        "current_state": f"Turns {turns[0]} to {turns[-1]} were summarised." if turns else "No turn was summarised.",
    }
    return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, summary)])


def build_summariser() -> FunctionModel:
    return FunctionModel(summariser, model_name=SCRIPTED_MODEL)
