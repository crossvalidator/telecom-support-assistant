FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.6.14 /uv /usr/local/bin/uv
WORKDIR /app

# Dependencies first, so editing the source does not reinstall them.
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-install-project
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1

# The embedding model is downloaded here, into the image. Nothing is fetched at
# run time, and no API key is needed to make embeddings.
ENV EMBEDDING_MODEL="BAAI/bge-small-en-v1.5" FASTEMBED_CACHE_PATH=/opt/models HF_HUB_DISABLE_TELEMETRY=1
RUN python -c "import os; from fastembed import TextEmbedding; m = TextEmbedding(os.environ['EMBEDDING_MODEL']); print(len(next(iter(m.embed(['ready'])))), 'dimensions')"
ENV HF_HUB_OFFLINE=1

COPY sql ./sql
COPY docs ./docs
COPY scripts ./scripts
COPY data ./data
COPY src ./src
COPY tests ./tests
RUN uv sync --frozen
