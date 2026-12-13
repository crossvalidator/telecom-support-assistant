"""The only code that makes embeddings.

A small local model (``BAAI/bge-small-en-v1.5``, 384 numbers per text) run on
the CPU through the ``fastembed`` library. The Docker image carries the model
file, so nothing is fetched at run time and no API key is needed.

The model is loaded once per process, on first use. Calls here block for a
few milliseconds of CPU work; code on an event loop runs them in a thread
with ``asyncio.to_thread``. They are the only work this code sends to a thread.
"""

from __future__ import annotations

import threading

from ..config import settings

DIMENSIONS = 384  # fixed by the model; the embedding column in sql/schema.sql is vector(384)

_model = None
_lock = threading.Lock()


def model_name() -> str:
    return settings.embedding_model


def _load():
    global _model
    with _lock:
        if _model is None:
            from fastembed import TextEmbedding  # imported here: it is slow, and only two callers need it

            _model = TextEmbedding(settings.embedding_model)
        return _model


def embed_texts(texts: list[str]) -> list[list[float]]:
    """Embeddings for document chunks, in the order given."""
    return [vector.tolist() for vector in _load().passage_embed(texts)]


def embed_query(query: str) -> list[float]:
    """The embedding for one search query."""
    return next(iter(_load().query_embed(query))).tolist()


def to_sql(vector: list[float]) -> str:
    """A vector in the text form pgvector reads: ``[0.1,0.2,...]``."""
    return "[" + ",".join(f"{value:.7g}" for value in vector) + "]"
