"""The only code that runs the reranker.

Search merges two rankings by position alone. A reranker reads the question
beside each candidate section and gives the pair one relevance score, which
orders the candidates better than their positions do. It is a small local
model (``Xenova/ms-marco-MiniLM-L-6-v2``, about 80 MB) run on the CPU through
the ``fastembed`` library. The Docker image carries the model file, so
nothing is fetched at run time and no API key is needed.

The model reads only the start of each section: its heading path and the
first ``RERANK_WORDS`` words. Scoring time grows with the text read, and a
section's subject is in its heading and opening lines. Read whole, the two
long lists of the manual look a little relevant to every question, and
cost most of the time.

The score orders candidates. It does not say whether a question is covered:
a customer's wording scores low even against the right section, so no
cut-off is taken from it.

The model is loaded once per process. Scoring blocks for some tenths of a
second of CPU work; code on an event loop runs it in a thread.
"""

from __future__ import annotations

import threading

from ..config import settings

_model = None
_lock = threading.Lock()


def model_name() -> str:
    """Empty when reranking is turned off."""
    return settings.rerank_model


def loaded() -> bool:
    return _model is not None


def load():
    """Read the model file, once. Takes a second or so the first time and nothing after."""
    global _model
    with _lock:
        if _model is None:
            from fastembed.rerank.cross_encoder import TextCrossEncoder  # imported here: it is slow

            _model = TextCrossEncoder(settings.rerank_model)
        return _model


def passage(heading_path: list[str], text: str) -> str:
    """What the model reads for one section."""
    return " ".join(f"{' > '.join(heading_path)}\n{text}".split()[: settings.rerank_words])


def score(query: str, passages: list[str]) -> list[float]:
    """One relevance score per passage, in the order given. Higher is more relevant; the scale has no fixed ends."""
    return [float(value) for value in load().rerank(query, passages)]
