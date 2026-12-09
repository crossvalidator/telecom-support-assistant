"""Ingestion writes each chunk once and does no work it has already done."""

import pytest

from telco import db
from telco.knowledge import embedding, ingest

DOC = {"id": "test-doc", "title": "Test document", "source_url": "https://example.com/test.md"}
TEXT = "# Alpha\nThe first section.\n\n# Beta\nThe second section.\n\n# Gamma\nThe third section.\n"


@pytest.fixture
def test_doc(schema):
    yield
    db.execute("DELETE FROM support.documents WHERE document_id = 'test-doc'")


def chunk_ids() -> list[str]:
    return [r["chunk_id"] for r in db.query("SELECT chunk_id FROM support.doc_chunks WHERE document_id = 'test-doc' ORDER BY position")]


def test_the_manual_is_ingested(knowledge):
    assert knowledge["tech-support-manual"]["chunks"] == 34
    row = db.query_one(
        "SELECT count(*) AS chunks, count(embedding) AS embedded, count(DISTINCT embedding_model) AS models, "
        "min(vector_dims(embedding)) AS dims FROM support.doc_chunks WHERE document_id = 'tech-support-manual'"
    )
    assert row == {"chunks": 34, "embedded": 34, "models": 1, "dims": embedding.DIMENSIONS}


def test_ingesting_again_embeds_nothing(knowledge):
    assert ingest.ingest()["tech-support-manual"] == {"chunks": 34, "embedded": 0, "deleted": 0}


def test_only_a_changed_chunk_is_embedded_again(test_doc):
    assert ingest.ingest_document(DOC, TEXT) == {"chunks": 3, "embedded": 3, "deleted": 0}
    assert ingest.ingest_document(DOC, TEXT) == {"chunks": 3, "embedded": 0, "deleted": 0}
    changed = TEXT.replace("The second section.", "The second section, rewritten.")
    assert ingest.ingest_document(DOC, changed) == {"chunks": 3, "embedded": 1, "deleted": 0}
    stored = db.query_one("SELECT text FROM support.doc_chunks WHERE chunk_id = 'test-doc#beta'")
    assert stored["text"] == "The second section, rewritten."


def test_a_removed_section_is_deleted_and_a_moved_one_is_not_embedded_again(test_doc):
    ingest.ingest_document(DOC, TEXT)
    without_alpha = TEXT.replace("# Alpha\nThe first section.\n\n", "")
    assert ingest.ingest_document(DOC, without_alpha) == {"chunks": 2, "embedded": 0, "deleted": 1}
    assert chunk_ids() == ["test-doc#beta", "test-doc#gamma"]
    # Beta moved up the file: its line numbers follow it.
    assert db.query_one("SELECT line_start FROM support.doc_chunks WHERE chunk_id = 'test-doc#beta'")["line_start"] == 2


def test_a_different_embedding_model_embeds_everything_again(test_doc, monkeypatch):
    ingest.ingest_document(DOC, TEXT)
    monkeypatch.setattr(embedding, "model_name", lambda: "some-other-model")
    assert ingest.ingest_document(DOC, TEXT) == {"chunks": 3, "embedded": 3, "deleted": 0}
    models = db.query("SELECT DISTINCT embedding_model FROM support.doc_chunks WHERE document_id = 'test-doc'")
    assert models == [{"embedding_model": "some-other-model"}]
