"""Search returns the section a person would expect, and still answers when the dense ranking is unavailable.

These are regression checks on a handful of questions, not a measure of
retrieval quality. That needs a larger labelled set and is a later step.
"""

from pathlib import Path

import pytest

from telco.config import settings
from telco.knowledge import embedding, retrieval
from telco.knowledge.retrieval import reciprocal_rank_fusion

MANUAL_URL = "https://github.com/sierra-research/tau2-bench/blob/d92229001ad574251e4696545abcae1e74c3edaf/data/tau2/domains/telecom/tech_support_manual.md"


def anchors(found: dict) -> list[str]:
    return [hit["url"].rsplit("#", 1)[1] for hit in found["results"]]


@pytest.mark.parametrize(
    ("question", "expected", "within"),
    [
        ("my SIM card is locked and asks for a PUK", "sim-card-issues", 1),
        ("VPN makes everything slow", "vpn-connection-issues", 1),
        ("MMSC URL", "verifying-apn-mmsc-url-for-mms", 1),
        ("my line was suspended", "line-suspension", 1),
        ("how do I turn off data saver", "data-saver-mode", 2),
        ("check_apn_settings", "incorrect-apn-settings", 2),
        ("I used up all my data this month", "data-plan-limits-reached", 2),
        ("I can't send picture messages", "common-mms-issues-and-causes", 4),
        ("mobile data does not work while I am travelling abroad", "addressing-data-roaming-problems", 4),
    ],
)
async def test_a_question_finds_its_section(knowledge, question, expected, within):
    found = await retrieval.search(question)
    assert found["dense"] is True
    assert expected in anchors(found)[:within], anchors(found)


async def test_a_question_in_the_customers_own_words_is_found_by_meaning(knowledge):
    """Only one section shares a word with this question; the rest come from the dense ranking."""
    found = await retrieval.search("photos won't go through to my friend")
    assert any("mms" in anchor or "messaging" in anchor for anchor in anchors(found))
    assert any(hit["full_text_rank"] is None and hit["dense_similarity"] for hit in found["results"])


async def test_search_still_answers_when_the_query_cannot_be_embedded(knowledge, monkeypatch):
    def broken(query: str):
        raise RuntimeError("embedding model unavailable")

    monkeypatch.setattr(embedding, "embed_query", broken)
    found = await retrieval.search("MMSC URL")
    assert found["dense"] is False
    assert anchors(found)[0] == "verifying-apn-mmsc-url-for-mms"
    assert all(hit["dense_similarity"] is None for hit in found["results"])


@pytest.mark.parametrize("question", ["what's the weather in Paris tomorrow", "how do I bake sourdough bread", "hello"])
async def test_a_question_the_manual_does_not_cover_finds_nothing(knowledge, question):
    assert (await retrieval.search(question))["results"] == []


async def test_a_result_carries_what_a_reference_needs(knowledge):
    found = await retrieval.search("data saver")
    assert len(found["results"]) == settings.search_top_k
    hit = next(h for h in found["results"] if h["url"].endswith("#data-saver-mode"))
    assert hit["url"] == f"{MANUAL_URL}#data-saver-mode"
    assert hit["document"] == "Tech support manual"
    assert hit["heading_path"][-1] == "Data Saver Mode"
    # The line range points at exactly the text that was returned.
    lines = (Path(settings.data_dir) / "tech_support_manual.md").read_text().splitlines()
    assert "\n".join(lines[hit["lines"][0] - 1 : hit["lines"][1]]) == hit["text"]


def test_reciprocal_rank_fusion():
    merged = reciprocal_rank_fusion([["a", "b", "c"], ["b", "a", "d"]])
    # a and b appear in both lists; each is first in one and second in the other, so they tie.
    assert [item for item, _ in merged] == ["a", "b", "c", "d"]
    assert merged[0][1] == merged[1][1] == pytest.approx(1 / 61 + 1 / 62)
    assert merged[2][1] == merged[3][1] == pytest.approx(1 / 63)
    # One list alone gives its own order back.
    assert [item for item, _ in reciprocal_rank_fusion([["x", "y"], []])] == ["x", "y"]
