"""References: the model writes a marker, code writes the link.

``search_manual`` gives every section a short marker such as ``S12``. The
model puts ``[S12]`` after a statement that section supports. It never writes
a URL. Here the marker becomes a markdown link to that section of the source
document, and a marker for a section the search never returned is refused.

The link's text is the section's heading; its address is the document's URL
plus the section's anchor.
"""

from __future__ import annotations

import re
from typing import Any, Iterable

from pydantic_ai.messages import ModelMessage, ToolReturnPart

MARKER = re.compile(r"\[(S\d+)\]")
# The start of something that may still become a marker: "[", "[S", "[S1", "[S12".
_PARTIAL = re.compile(r"\[(S\d*)?$")
SEARCH_TOOL = "search_manual"


def sections_in(messages: Iterable[ModelMessage]) -> dict[str, dict[str, Any]]:
    """Every section a search has returned in these messages, by marker."""
    found: dict[str, dict[str, Any]] = {}
    for message in messages:
        for part in message.parts:
            if isinstance(part, ToolReturnPart) and part.tool_name == SEARCH_TOOL and isinstance(part.content, dict):
                for section in part.content.get("results", []):
                    found[section["ref"]] = section
    return found


def markers(text: str) -> list[str]:
    """The markers in a reply, in order, each once."""
    return list(dict.fromkeys(MARKER.findall(text)))


def link(section: dict[str, Any]) -> str:
    return f"[{section['heading_path'][-1]}]({section['url']})"


def render(text: str, sections: dict[str, dict[str, Any]]) -> str:
    """Replace each known marker with its link. An unknown marker is left as it is."""
    return MARKER.sub(lambda m: f"({link(sections[m.group(1)])})" if m.group(1) in sections else m.group(0), text)


def references(text: str, sections: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """The sections a reply cites, as data: what a client needs to show or check a reference."""
    return [
        {
            "ref": ref,
            "chunk_id": sections[ref]["chunk_id"],
            "document": sections[ref]["document"],
            "heading_path": sections[ref]["heading_path"],
            "url": sections[ref]["url"],
            "lines": sections[ref]["lines"],
            "text": sections[ref]["text"],
        }
        for ref in markers(text)
        if ref in sections
    ]


def problem(text: str, sections: dict[str, dict[str, Any]], *, searched: bool, first_try: bool) -> str | None:
    """What is wrong with a reply's references, as a message for the model, or ``None`` if nothing is.

    * A marker for a section no search returned is always refused.
    * A reply with no marker, in a turn that searched and found sections, is
      sent back once. The model may then cite, or say the manual does not cover
      the question; code cannot tell which is right, so the second reply stands.
    """
    unknown = [ref for ref in markers(text) if ref not in sections]
    if unknown:
        return (
            f"These references were not returned by {SEARCH_TOOL}: {', '.join(unknown)}. "
            f"Cite only sections a search returned, using their marker exactly, for example [{next(iter(sections), 'S1')}]."
        )
    if searched and first_try and not markers(text):
        return (
            f"You searched the manual but cited nothing. After each statement taken from a section, put that section's "
            f"marker, for example [{next(iter(sections), 'S1')}]. If no section answers the question, say that the manual does not cover it."
        )
    return None


class LinkStream:
    """Turn markers into links in text that arrives in pieces.

    A marker can be split across pieces (``[S1`` then ``2]``), so text from an
    opening bracket that may still become a marker is held back until it is
    complete or clearly something else.
    """

    def __init__(self, sections: dict[str, dict[str, Any]]) -> None:
        self.sections = sections
        self.held = ""

    def feed(self, piece: str) -> str:
        text = self.held + piece
        partial = _PARTIAL.search(text)
        self.held = text[partial.start() :] if partial else ""
        ready = text[: partial.start()] if partial else text
        return render(ready, self.sections)

    def flush(self) -> str:
        text, self.held = self.held, ""
        return text
