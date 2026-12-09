"""The agent's instructions.

``instructions.md`` is the provider's policy (``data/main_policy.md``) word
for word, except for the passages listed in ``docs/policy-edits.md``, followed
by a short section on how this system works. A test fails if any other line
of the policy is missing from it.

Two things are filled in at the start of each turn: the current time, from the
scenario clock, and who the conversation row says the customer is.
"""

from __future__ import annotations

from pathlib import Path

from ..clock import scenario_now

PATH = Path(__file__).parent / "instructions.md"


def source() -> str:
    return PATH.read_text()


def render(customer: dict[str, str] | None = None) -> str:
    """The instructions as the model sees them at the start of a turn."""
    identified = (
        f"The user has been identified as {customer['full_name']}, customer ID {customer['customer_id']}."
        if customer
        else "The user has not been identified yet."
    )
    now = scenario_now()
    offset = now.strftime("%z")
    stamp = f"{now:%Y-%m-%d %H:%M:%S} UTC{offset[:3]}:{offset[3:]}"
    return source().replace("{now}", stamp).replace("{identified}", identified).strip()
