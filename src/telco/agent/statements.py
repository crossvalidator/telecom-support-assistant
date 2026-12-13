"""Things said to the customer, and to the model, by code instead of by the model.

Some moments need a message but no judgement: "you accepted the payment
request and it is being processed" states a fact the system has just recorded.
Code writes those. It is instant, costs nothing, cannot be wrong, and does not
wake the agent while a payment is in progress.

Messages written by code *for the model* carry a marker so the model can tell
them from what the customer typed. They are still ordinary user-role messages:
a model API has no other place for them.
"""

from __future__ import annotations

from pydantic_ai.messages import ModelMessagesTypeAdapter, ModelRequest, ModelResponse, TextPart, UserPromptPart

from .. import conversations

MARKER = "[Automated message]"


def automated(text: str) -> str:
    return f"{MARKER} {text}"


async def record(*, turn_id: str, conversation_id: str, key: str, happened: str, said: str) -> bool:
    """Save a message code wrote to the customer, as a finished turn. Returns False if it was already saved.

    The model's history gets both halves: what happened, as an automated
    message, and what the customer was told, as the assistant's own words, so
    a later turn knows it was said.
    """
    messages = ModelMessagesTypeAdapter.dump_python(
        [ModelRequest(parts=[UserPromptPart(automated(happened))]), ModelResponse(parts=[TextPart(said)])], mode="json"
    )
    return await conversations.record_statement(
        turn_id=turn_id, conversation_id=conversation_id, idempotency_key=key, text=automated(happened), reply=said, messages=messages
    )
