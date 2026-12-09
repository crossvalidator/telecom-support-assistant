"""Split a markdown document into chunks that follow its own structure.

A chunk is one heading and the text under it, up to the next heading of any
level. It keeps the path of headings above it, because a heading alone can be
ambiguous: the manual has two sections called "Airplane Mode", one about
cellular service and one about mobile data.

Sections are self-contained, so chunks do not overlap; the heading path
carries the context that overlap would.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
MAX_WORDS = 350


@dataclass(frozen=True)
class Chunk:
    position: int  # order in the document, from 0
    heading_path: tuple[str, ...]  # e.g. ("Mobile Data", "Troubleshooting", "Airplane Mode")
    anchor: str  # the heading's link target, e.g. "airplane-mode-1"
    part: int  # 1, or higher when a long section was split
    line_start: int  # first and last line in the source file, counted from 1
    line_end: int
    text: str

    @property
    def key(self) -> str:
        """Stable within a document: the same section gets the same key on every run."""
        return self.anchor if self.part == 1 else f"{self.anchor}~{self.part}"

    @property
    def indexed_text(self) -> str:
        """What is embedded: the heading path, then the text."""
        return " > ".join(self.heading_path) + "\n" + self.text


class Anchors:
    """Link targets for headings, by the rule GitHub uses when it shows a markdown file.

    Lowercase; drop everything except letters, digits, spaces, hyphens and
    underscores; turn each space into a hyphen. A heading whose target is
    already taken gets ``-1``, ``-2`` and so on.
    """

    def __init__(self) -> None:
        self._seen: dict[str, int] = {}

    def next(self, heading: str) -> str:
        kept = [c for c in heading.strip().lower() if c in " -_" or unicodedata.category(c)[0] in "LN"]
        slug = "".join(kept).replace(" ", "-")
        count = self._seen.get(slug, 0)
        self._seen[slug] = count + 1
        return slug if count == 0 else f"{slug}-{count}"


def _split(lines: list[tuple[int, str]], max_words: int) -> list[list[tuple[int, str]]]:
    """Cut a long section into parts of at most ``max_words``, only where a new block starts.

    A block starts at a line that is not indented and follows a blank line or
    is a list item, so a list item and the bullets under it stay together.
    """
    blocks: list[list[tuple[int, str]]] = []
    for number, line in lines:
        starts_block = bool(line.strip()) and not line[0].isspace()
        if starts_block or not blocks:
            blocks.append([])
        blocks[-1].append((number, line))

    parts: list[list[tuple[int, str]]] = [[]]
    words = 0
    for block in blocks:
        size = sum(len(line.split()) for _, line in block)
        if parts[-1] and words + size > max_words:
            parts.append([])
            words = 0
        parts[-1].extend(block)
        words += size
    return parts


def chunk_markdown(text: str, max_words: int = MAX_WORDS) -> list[Chunk]:
    anchors = Anchors()
    path: list[tuple[int, str]] = []  # (level, heading) of the headings we are inside
    sections: list[tuple[tuple[str, ...], str, list[tuple[int, str]]]] = []
    in_code = False

    for number, line in enumerate(text.splitlines(), start=1):
        if line.lstrip().startswith("```"):
            in_code = not in_code
        match = None if in_code else HEADING.match(line)
        if match:
            level, heading = len(match.group(1)), match.group(2)
            path = [(lvl, name) for lvl, name in path if lvl < level] + [(level, heading)]
            # Every heading takes an anchor, also one with no text of its own, as on GitHub.
            sections.append((tuple(name for _, name in path), anchors.next(heading), []))
        elif sections:
            sections[-1][2].append((number, line))

    chunks: list[Chunk] = []
    for heading_path, anchor, lines in sections:
        # Drop blank lines at both ends; a heading with nothing under it makes no chunk.
        while lines and not lines[0][1].strip():
            lines = lines[1:]
        while lines and not lines[-1][1].strip():
            lines = lines[:-1]
        if not lines:
            continue
        words = sum(len(line.split()) for _, line in lines)
        for part, part_lines in enumerate(_split(lines, max_words) if words > max_words else [lines], start=1):
            while part_lines and not part_lines[-1][1].strip():
                part_lines = part_lines[:-1]
            chunks.append(
                Chunk(
                    position=len(chunks),
                    heading_path=heading_path,
                    anchor=anchor,
                    part=part,
                    line_start=part_lines[0][0],
                    line_end=part_lines[-1][0],
                    text="\n".join(line for _, line in part_lines),
                )
            )
    return chunks
