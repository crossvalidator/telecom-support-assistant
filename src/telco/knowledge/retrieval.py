"""Search the ingested documents: two rankings, merged.

    python -m telco.knowledge.retrieval "my internet is slow abroad"

1. Full-text: Postgres full-text search over heading path and text. Good at
   exact terms such as ``check_apn_settings`` or "MMSC".
2. Dense: distance between the query's embedding and each chunk's. Good at a
   customer's own words, such as "can't send photos".
3. Merge by reciprocal rank fusion: a chunk's score is the sum, over the
   rankings it appears in, of 1 / (60 + its rank). It uses positions, not
   scores, so the two kinds of score never need to be put on one scale.

If the query cannot be embedded, the full-text ranking is used alone and the
result says so. A reranker would go after the merge; there is none yet.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from .. import db
from ..config import settings
from . import embedding

log = logging.getLogger("telco.retrieval")

CANDIDATES = 10  # how many each ranking contributes
RRF_K = 60  # the constant from the original reciprocal rank fusion paper; larger flattens the difference between ranks


async def full_text_ranking(query: str, limit: int = CANDIDATES) -> list[str]:
    """Chunk IDs, best first. The query's words are joined with OR: a customer's
    sentence rarely has every word in one section."""
    rows = await db.query(
        "WITH q AS (SELECT replace(plainto_tsquery('english', %s)::text, '&', '|')::tsquery AS query) "
        "SELECT chunk_id FROM support.doc_chunks, q WHERE q.query::text <> '' AND tsv @@ q.query "
        "ORDER BY ts_rank_cd(tsv, q.query) DESC, chunk_id LIMIT %s",
        (query, limit),
    )
    return [row["chunk_id"] for row in rows]


async def dense_ranking(vector: list[float], limit: int = CANDIDATES) -> list[tuple[str, float]]:
    """(chunk ID, cosine similarity), best first. With a few dozen chunks this is an exact scan."""
    rows = await db.query(
        "SELECT chunk_id, 1 - (embedding <=> %(v)s::vector) AS similarity FROM support.doc_chunks "
        "WHERE embedding IS NOT NULL AND embedding_model = %(model)s ORDER BY embedding <=> %(v)s::vector, chunk_id LIMIT %(limit)s",
        {"v": embedding.to_sql(vector), "model": embedding.model_name(), "limit": limit},
    )
    return [(row["chunk_id"], float(row["similarity"])) for row in rows]


def reciprocal_rank_fusion(rankings: list[list[str]], k: int = RRF_K) -> list[tuple[str, float]]:
    """Merge rankings into one. Returns (ID, score), best first; ties keep the order of first appearance."""
    scores: dict[str, float] = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking, start=1):
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda pair: -pair[1])


async def _load(chunk_ids: list[str]) -> dict[str, dict[str, Any]]:
    rows = await db.query(
        "SELECT c.chunk_id, c.document_id, c.position, d.title, d.source_url, c.heading_path, c.anchor, c.line_start, c.line_end, c.text "
        "FROM support.doc_chunks c JOIN support.documents d USING (document_id) WHERE c.chunk_id = ANY(%s)",
        (chunk_ids,),
    )
    return {row["chunk_id"]: row for row in rows}


async def search(query: str, top_k: int | None = None) -> dict[str, Any]:
    """Returns ``{"results": [...], "dense": bool}``. ``dense`` is False when the embedding ranking could not be used."""
    top_k = top_k or settings.search_top_k
    text_ids = await full_text_ranking(query)
    dense: list[tuple[str, float]] = []
    dense_used = True
    try:
        # The embedding is CPU work, so it runs in a thread and the event loop stays free.
        dense = await dense_ranking(await asyncio.to_thread(embedding.embed_query, query))
    except Exception:
        # Search still answers from full-text alone.
        dense_used = False
        log.warning("dense ranking unavailable; using full-text only", exc_info=True)

    similarity = dict(dense)
    # Nothing matched a word, and nothing is close in meaning: the documents do not cover this.
    if not text_ids and (not dense or dense[0][1] < settings.search_min_similarity):
        return {"results": [], "dense": dense_used}

    merged = reciprocal_rank_fusion([text_ids, [chunk_id for chunk_id, _ in dense]])[:top_k]
    rows = await _load([chunk_id for chunk_id, _ in merged])
    results = []
    for chunk_id, score in merged:
        row = rows[chunk_id]
        results.append(
            {
                # What the model writes to cite this section, as "[S12]". Unique within one document; a second
                # document would need its own letter.
                "ref": f"S{row['position']}",
                "chunk_id": chunk_id,
                "document": row["title"],
                "heading_path": row["heading_path"],
                "url": f"{row['source_url']}#{row['anchor']}",
                "lines": [row["line_start"], row["line_end"]],
                "text": row["text"],
                "score": round(score, 5),
                "full_text_rank": text_ids.index(chunk_id) + 1 if chunk_id in text_ids else None,
                "dense_similarity": round(similarity[chunk_id], 3) if chunk_id in similarity else None,
            }
        )
    return {"results": results, "dense": dense_used}


async def main(query: str) -> None:
    found = await search(query)
    print("dense ranking used:", found["dense"])
    for n, hit in enumerate(found["results"], start=1):
        print(f"{n}. {' > '.join(hit['heading_path'])}")
        print(f"   score {hit['score']}  full-text rank {hit['full_text_rank']}  similarity {hit['dense_similarity']}")
        print(f"   {hit['url']}")
    await db.close()


if __name__ == "__main__":
    import sys

    asyncio.run(main(" ".join(sys.argv[1:])))
