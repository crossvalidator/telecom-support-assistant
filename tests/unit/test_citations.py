from telco.agent import citations

SECTIONS = {
    "S12": {
        "ref": "S12", "chunk_id": "manual#data-saver-mode", "document": "Manual", "heading_path": ["Mobile Data", "Data Saver Mode"],
        "url": "https://example.test/manual.md#data-saver-mode", "lines": [10, 20], "text": "Turn it off.",
    }
}  # fmt: skip
LINK = "([Data Saver Mode](https://example.test/manual.md#data-saver-mode))"


def test_known_marker_becomes_a_link_and_unknown_is_left_alone():
    assert citations.render("Turn it off [S12]. Then [S7].", SECTIONS) == f"Turn it off {LINK}. Then [S7]."
    assert citations.markers("a [S12] b [S7] c [S12]") == ["S12", "S7"]
    assert [r["chunk_id"] for r in citations.references("a [S12] b [S7]", SECTIONS)] == ["manual#data-saver-mode"]


def test_marker_split_across_pieces_is_still_linked():
    for pieces in (["Off [S12] now"], ["Off ", "[", "S", "1", "2", "]", " now"], ["Off [S1", "2] now"], ["Off [S12", "] now"]):
        stream = citations.LinkStream(SECTIONS)
        out = "".join(stream.feed(piece) for piece in pieces) + stream.flush()
        assert out == f"Off {LINK} now", pieces


def test_text_that_only_looks_like_a_marker_is_passed_through():
    stream = citations.LinkStream(SECTIONS)
    out = "".join(stream.feed(piece) for piece in ["see [", "Settings] and [S", "IM] and [S1"]) + stream.flush()
    assert out == "see [Settings] and [SIM] and [S1"


def test_what_is_wrong_with_a_reply():
    assert "S7" in citations.problem("Do it [S7].", SECTIONS, searched=True, first_try=True)
    assert "cited nothing" in citations.problem("Do it.", SECTIONS, searched=True, first_try=True)
    # Sent back once only: the model may be right that nothing applies.
    assert citations.problem("The manual does not cover that.", SECTIONS, searched=True, first_try=False) is None
    assert citations.problem("Your plan is Basic.", {}, searched=False, first_try=True) is None
    assert citations.problem("Do it [S12].", SECTIONS, searched=True, first_try=True) is None
