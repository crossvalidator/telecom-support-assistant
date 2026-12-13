"""Put the documents named in ``data/docs.toml`` into Postgres, ready to search.

    python -m telco.knowledge.ingest

    manifest -> chunk each document -> embed what is new or changed -> write

Running it again changes nothing: a chunk is embedded only if its text, or the
embedding model, differs from what is stored. So it is safe on every start,
and adding a document is one manifest entry and a re-run.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import tomllib
from pathlib import Path
from typing import Any

from .. import db
from ..config import settings
from ..observability import logs
from . import embedding
from .chunking import chunk_markdown

log = logging.getLogger("telco.ingest")


def read_manifest(path: Path | None = None) -> list[dict[str, str]]:
    path = path or Path(settings.data_dir) / "docs.toml"
    return tomllib.loads(path.read_text())["documents"]


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


async def ingest_document(document: dict[str, str], text: str) -> dict[str, int]:
    """Bring one document's chunks in Postgres in line with ``text``. Returns what it did."""
    document_id, model = document["id"], embedding.model_name()
    chunks = {f"{document_id}#{chunk.key}": chunk for chunk in chunk_markdown(text)}
    stored = {
        row["chunk_id"]: row
        for row in await db.query(
            "SELECT chunk_id, text_hash, embedding_model FROM support.doc_chunks WHERE document_id = %s", (document_id,)
        )
    }

    def unchanged(chunk_id: str) -> bool:
        row = stored.get(chunk_id)
        return row is not None and row["text_hash"] == _hash(chunks[chunk_id].indexed_text) and row["embedding_model"] == model

    to_embed = [chunk_id for chunk_id in chunks if not unchanged(chunk_id)]
    # The slow part, done before the transaction opens.
    vectors = dict(zip(to_embed, await asyncio.to_thread(embedding.embed_texts, [chunks[c].indexed_text for c in to_embed]))) if to_embed else {}
    gone = [chunk_id for chunk_id in stored if chunk_id not in chunks]

    async with db.transaction() as conn:
        await conn.execute(
            "INSERT INTO support.documents (document_id, title, source_url, content_hash) VALUES (%s, %s, %s, %s) "
            "ON CONFLICT (document_id) DO UPDATE SET title = EXCLUDED.title, source_url = EXCLUDED.source_url, "
            "content_hash = EXCLUDED.content_hash, ingested_at = now()",
            (document_id, document["title"], document["source_url"], _hash(text)),
        )
        for chunk_id, chunk in chunks.items():
            row: dict[str, Any] = {
                "chunk_id": chunk_id, "document_id": document_id, "position": chunk.position,
                "heading_path": list(chunk.heading_path), "anchor": chunk.anchor, "line_start": chunk.line_start,
                "line_end": chunk.line_end, "text": chunk.text, "text_hash": _hash(chunk.indexed_text),
            }  # fmt: skip
            if chunk_id in vectors:
                await conn.execute(
                    "INSERT INTO support.doc_chunks (chunk_id, document_id, position, heading_path, anchor, line_start, "
                    "line_end, text, text_hash, embedding, embedding_model) VALUES (%(chunk_id)s, %(document_id)s, "
                    "%(position)s, %(heading_path)s, %(anchor)s, %(line_start)s, %(line_end)s, %(text)s, %(text_hash)s, "
                    "%(embedding)s::vector, %(model)s) ON CONFLICT (chunk_id) DO UPDATE SET position = EXCLUDED.position, "
                    "heading_path = EXCLUDED.heading_path, anchor = EXCLUDED.anchor, line_start = EXCLUDED.line_start, "
                    "line_end = EXCLUDED.line_end, text = EXCLUDED.text, text_hash = EXCLUDED.text_hash, "
                    "embedding = EXCLUDED.embedding, embedding_model = EXCLUDED.embedding_model",
                    {**row, "embedding": embedding.to_sql(vectors[chunk_id]), "model": model},
                )
            else:
                # Same text and model: only its place in the file may have moved.
                await conn.execute(
                    "UPDATE support.doc_chunks SET position = %(position)s, line_start = %(line_start)s, "
                    "line_end = %(line_end)s WHERE chunk_id = %(chunk_id)s",
                    row,
                )
        if gone:
            await conn.execute("DELETE FROM support.doc_chunks WHERE chunk_id = ANY(%s)", (gone,))
    return {"chunks": len(chunks), "embedded": len(to_embed), "deleted": len(gone)}


async def ingest() -> dict[str, dict[str, int]]:
    """Ingest every document in the manifest, and drop any document no longer listed."""
    manifest = read_manifest()
    report = {}
    for document in manifest:
        text = (Path(settings.data_dir) / document["path"]).read_text()
        report[document["id"]] = await ingest_document(document, text)
        log.info("document ingested", extra={"document_id": document["id"], **report[document["id"]]})
    await db.execute("DELETE FROM support.documents WHERE NOT (document_id = ANY(%s))", ([d["id"] for d in manifest],))
    return report


async def main() -> None:
    logs.configure("ingest")
    await db.apply_schema()
    await ingest()
    await db.close()


if __name__ == "__main__":
    asyncio.run(main())
