"""Chunks follow the manual's headings, and their link targets are the ones GitHub makes."""

import json
import re
from pathlib import Path

from telco.config import settings
from telco.knowledge.chunking import Anchors, chunk_markdown

MANUAL = (Path(settings.data_dir) / "tech_support_manual.md").read_text()
CHUNKS = chunk_markdown(MANUAL)
# The anchors GitHub's own page shows for this file, in order. Saved from the rendered page.
GITHUB_ANCHORS = json.loads((Path(__file__).parent / "github_anchors.json").read_text())


def test_anchors_are_the_ones_github_makes():
    anchors = Anchors()
    headings = [m.group(1) for line in MANUAL.splitlines() if (m := re.match(r"^#{1,6}\s+(.*?)\s*$", line))]
    assert [anchors.next(heading) for heading in headings] == GITHUB_ANCHORS
    assert len(GITHUB_ANCHORS) == 36


def test_the_awkward_cases():
    anchors = Anchors()
    assert anchors.next("Airplane Mode") == "airplane-mode"
    assert anchors.next("Airplane Mode") == "airplane-mode-1"  # a repeated heading
    assert anchors.next("Fix Actions (Write/Modify)") == "fix-actions-writemodify"  # punctuation goes
    assert anchors.next("What is MMS?") == "what-is-mms"
    assert anchors.next("Your Phone's Wi-Fi") == "your-phones-wi-fi"  # hyphens stay


def test_one_chunk_per_heading_that_has_text():
    # 36 headings; 3 have no text of their own; the longest section is split in two.
    assert len(CHUNKS) == 34
    assert len({chunk.anchor for chunk in CHUNKS}) == 33
    empty = {"troubleshooting-service-problems", "troubleshooting-mobile-data-problems", "troubleshooting-mms-problems"}
    assert empty.isdisjoint(chunk.anchor for chunk in CHUNKS)
    assert [chunk.position for chunk in CHUNKS] == list(range(34))
    assert len({chunk.key for chunk in CHUNKS}) == 34


def test_the_heading_path_tells_the_two_airplane_mode_sections_apart():
    by_anchor = {chunk.anchor: chunk for chunk in CHUNKS}
    assert by_anchor["airplane-mode"].heading_path == (
        "Understanding and Troubleshooting Your Phone's Cellular Service", "Troubleshooting Service Problems", "Airplane Mode",
    )  # fmt: skip
    assert by_anchor["airplane-mode-1"].heading_path == (
        "Understanding and Troubleshooting Your Phone's Mobile Data", "Troubleshooting Mobile Data Problems", "Airplane Mode",
    )  # fmt: skip
    assert by_anchor["airplane-mode-1"].indexed_text.startswith("Understanding and Troubleshooting Your Phone's Mobile Data > ")


def test_a_long_section_is_split_between_list_items():
    parts = [chunk for chunk in CHUNKS if chunk.anchor == "diagnostic-actions-read-only"]
    assert [part.part for part in parts] == [1, 2]
    assert all(len(part.text.split()) <= 350 for part in CHUNKS)
    # Each part starts at a numbered item, and an item's bullets stay with it.
    assert re.match(r"^1\. ", parts[0].text) and re.match(r"^\d+\. ", parts[1].text)
    assert parts[0].line_end + 1 == parts[1].line_start
    # Every one of the 14 diagnostic actions is in exactly one part.
    numbered = [line for part in parts for line in part.text.splitlines() if re.match(r"^\d+\. ", line)]
    assert len(numbered) == 14


def test_line_ranges_point_at_the_chunks_own_text():
    lines = MANUAL.splitlines()
    for chunk in CHUNKS:
        assert "\n".join(lines[chunk.line_start - 1 : chunk.line_end]) == chunk.text


def test_a_heading_inside_a_code_block_is_not_a_heading():
    chunks = chunk_markdown("# Real\ntext\n```\n# not a heading\n```\nmore\n")
    assert [chunk.anchor for chunk in chunks] == ["real"]
    assert "# not a heading" in chunks[0].text
