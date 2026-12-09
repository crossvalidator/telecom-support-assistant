"""The agent's instructions.

``instructions.md`` is the provider's policy (``data/main_policy.md``) word
for word, except for the passages listed in ``docs/policy-edits.md``, followed
by a short section on how this system works. A test fails if any other line
of the policy is missing from it.

The text is the same for every customer and every turn, so a provider can
cache it. Nothing about the conversation is written into it. The agent learns
who the customer is from the result of ``identify_customer``, which stays in
the conversation, and can ask again with ``get_customer``.

The one value filled in is the current time, from the scenario clock. That is
a fixed setting, so it does not vary between requests.
"""

from __future__ import annotations

from pathlib import Path

from ..clock import scenario_now

PATH = Path(__file__).parent / "instructions.md"


def source() -> str:
    return PATH.read_text()


def render() -> str:
    """The instructions as the model sees them."""
    now = scenario_now()
    offset = now.strftime("%z")
    stamp = f"{now:%Y-%m-%d %H:%M:%S} UTC{offset[:3]}:{offset[3:]}"
    return source().replace("{now}", stamp).strip()
