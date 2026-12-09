"""The shapes the API accepts. One definition, checked on the way in."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class Decision(BaseModel):
    decision: Literal["approve", "decline"]
    amount_cents: int = Field(gt=0, description="The amount the customer was shown. Must match the request.")
    payment_method_id: str | None = Field(None, description="Required to approve: one of the customer's usable methods.")
    conversation_id: str | None = Field(
        None, description="The conversation the customer is in now, if not the one the request was made in. The outcome is reported there."
    )


class Resolution(BaseModel):
    outcome: Literal["paid", "failed"]
    note: str = Field(min_length=3, description="What the person checked.")


class Message(BaseModel):
    text: str = Field(min_length=1, max_length=4000, description="What the customer typed.")
