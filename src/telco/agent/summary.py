"""What a summary of this agent's conversation holds, and how the model is asked for one.

When a conversation grows very long, its older turns are sent to the model as
one summary. The service that does this is ``telco.context.compaction`` and
knows nothing about telecom. This file is this agent's part: the fields a
summary has, and the instructions for the model that writes it.

The fields can change. Raise ``VERSION`` when they do.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from ..config import SCRIPTED_MODEL, settings
from ..context import compacting
from ..context.compaction import Summary
from . import fake_model

# The name this agent's summaries are registered and queued under.
NAME = "support_agent"
VERSION = 1


class Customer(BaseModel):
    identified: bool = Field(description="Whether the customer was identified in the conversation.")
    customer_id: str | None = Field(default=None, description="The customer's ID, exactly as a tool returned it.")
    name: str | None = Field(default=None, description="The customer's name, exactly as a tool returned it.")


class Issue(BaseModel):
    what: str = Field(description="What the customer asked for or reported, in one sentence.")
    status: Literal["resolved", "open"]
    outcome: str = Field(default="", description="How it ended, or where it stands if it is open.")


class Fact(BaseModel):
    claim: str = Field(description="One thing a tool result or the customer established, in one sentence.")
    turn: int = Field(description="The number of the turn it was established in.")


class Step(BaseModel):
    step: str = Field(description="A troubleshooting step or other action that was tried.")
    result: str = Field(description="What happened.")


class PaymentRequest(BaseModel):
    bill_id: str
    amount: str = Field(description="The amount, exactly as a tool returned it.")
    status: str = Field(description="The request's status when it was last read.")


class ConversationSummary(BaseModel):
    customer: Customer
    issues: list[Issue] = Field(default_factory=list, description="Every separate thing the customer raised, oldest first.")
    established_facts: list[Fact] = Field(
        default_factory=list, description="What is known about the customer's account, lines, bills and plans, and what the customer said about their situation."
    )  # fmt: skip
    exact_identifiers: list[str] = Field(
        default_factory=list, description="IDs, phone numbers, amounts and dates that came up, copied exactly, each with a few words saying what it is."
    )  # fmt: skip
    steps_tried: list[Step] = Field(default_factory=list, description="What was already tried, so it is not suggested again.")
    payment_requests: list[PaymentRequest] = Field(default_factory=list, description="Every payment request made in the conversation.")
    commitments: list[str] = Field(default_factory=list, description="What the assistant told the customer would happen or is the case, and must not contradict later.")
    open_questions: list[str] = Field(default_factory=list, description="What the customer asked that has not been answered, and what the assistant asked that the customer has not answered.")
    current_state: str = Field(description="Where the conversation stands at the end of the part being summarised, in a sentence or two.")
    next_action: str = Field(default="", description="What the assistant was about to do or is waiting for, if anything.")


INSTRUCTIONS = """\
You are given the earlier part of a conversation between a telecom provider's support assistant and a customer. \
Write a summary of it in the fields you are given.

The assistant will carry the conversation on with only your summary and the most recent messages. \
Anything from the earlier part that is not in your summary is lost to it.

- Record only what the conversation shows. Do not guess, and do not add advice of your own.
- Copy IDs, phone numbers, amounts and dates exactly as they appear.
- Account data comes from tool results and can change. Record it as what was seen, with the number of its turn.
- A tool result shown as removed to save space tells you nothing about what it held. Do not record anything from it.
- If the text starts with a summary of still earlier turns, keep everything in it that still holds and change what the later turns changed. \
Your summary replaces that one.
- Be brief: one short sentence for each item, and no item twice.
"""

SUMMARY = Summary(version=VERSION, schema=ConversationSummary, instructions=INSTRUCTIONS)


def summarising_model() -> tuple[object, str]:
    """The model that writes this agent's summaries, and its name: the one in COMPACTION_MODEL, or the agent's own."""
    name = settings.compaction_model or settings.model_agent
    return (fake_model.build_summariser(), SCRIPTED_MODEL) if name == "fake" else (name, name)


# Loading this module makes the summary available to the job that writes one: see context/compacting.py.
_model, _model_name = summarising_model()
compacting.register(NAME, SUMMARY, model=_model, model_name=_model_name)
