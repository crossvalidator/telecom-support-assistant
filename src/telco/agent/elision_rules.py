"""What happens to each of this agent's tool results when a long conversation is shortened.

Every tool the agent has is listed here, with a rule or with ``NEVER``. A
test fails if a tool is missing. The service that applies the rules is
``telco.context.elision``.
"""

from __future__ import annotations

from typing import Any

from ..context.elision import NEVER, Rule, call_again


def headings_only(tool: str, result: Any) -> dict[str, Any]:
    """A manual search keeps each section's marker and heading and loses its text.

    The model can still see what was found and can still cite a section by
    its marker. The sections are under ``sections``, not ``results``, so no
    code takes a marker for a search result.

    A search with no sections is returned as it is, so it is not replaced:
    "nothing was found" is the useful fact, and it is already short.
    """
    if not isinstance(result, dict) or not result.get("results"):
        return result
    return {
        "elided": True,
        "sections": [{"ref": section["ref"], "heading": " > ".join(section["heading_path"])} for section in result["results"]],
        "message": f"The text of these sections was removed to save space. Call {tool} again if you need it.",
    }


RULES: dict[str, Rule | None] = {
    "search_manual": Rule(version=1, marker=headings_only),
    # Account data. A fresh read is also more correct than an old copy.
    "get_customer": Rule(version=1, marker=call_again),
    "get_lines": Rule(version=1, marker=call_again),
    "get_bills": Rule(version=1, marker=call_again),
    "get_plans": Rule(version=1, marker=call_again),
    # Small, and it says who the customer is.
    "identify_customer": NEVER,
    # Small, and about money.
    "get_payment_request": NEVER,
    "send_payment_request": NEVER,
    # It ends the conversation.
    "transfer_to_human_agents": NEVER,
}
