"""Settings for every process, read once from the environment."""

from __future__ import annotations

import os
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any


# The name recorded on a turn that the scripted model answered.
SCRIPTED_MODEL = "fake-agent"


@dataclass(frozen=True)
class Settings:
    # Our tables (schemas telecom and support) and DBOS's own (schema dbos) share this database.
    database_url: str = "postgresql://postgres:postgres@localhost:5450/platform"
    redis_url: str = "redis://localhost:6395/0"
    data_dir: str = str(Path(__file__).resolve().parents[2] / "data")
    sql_dir: str = str(Path(__file__).resolve().parents[2] / "sql")

    # Where the CLI finds the API.
    api_url: str = "http://localhost:8020"
    # The event stream waits this long on Redis for the next event before sending a keep-alive.
    events_wait_seconds: float = 5.0
    # How long a read from Redis may take. It must be longer than the wait above: a blocking read
    # that is allowed to last five seconds, on a client that gives up after five, fails half the time.
    redis_read_timeout_seconds: float = 15.0
    provider_base_url: str = "http://localhost:8021"
    provider_http_timeout_seconds: float = 5.0

    # Recovery finds a dead worker's workflows by this ID, so it must be the same after a restart.
    executor_id: str = "worker-1"

    # How long a customer has to approve or decline a payment request (real time).
    payment_request_ttl_seconds: float = 86400.0
    # Payment workflows allowed to run at once, across all workers.
    payments_concurrency: int = 10
    # A provider call is tried this many times, this far apart, the pause growing each time.
    step_max_attempts: int = 4
    step_retry_interval_seconds: float = 1.0
    step_backoff_rate: float = 2.0
    # If the provider cannot be reached at all, the charge is tried again in a later round.
    charge_rounds: int = 3
    charge_round_wait_seconds: float = 30.0
    # How often expired requests are closed and stranded approvals picked up (cron).
    sweep_schedule: str = "* * * * *"
    # An approved request with no charge started after this long is picked up by the sweep.
    stranded_after_seconds: float = 30.0

    # The local embedding model. The Docker image sets this and carries the model file.
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    # The local reranker, which orders a search's candidates. The Docker image sets this and carries the model
    # file. Empty turns reranking off: candidates keep the order the merge gave them.
    rerank_model: str = "Xenova/ms-marco-MiniLM-L-6-v2"
    # The reranker reads a section's heading path and this many words of it.
    rerank_words: int = 120
    # Scoring one search's candidates may take this long. Past it, the search answers in the merged order.
    rerank_timeout_seconds: float = 2.0
    # How many sections a search returns to the agent.
    search_top_k: int = 4
    # With no word in common, a query whose closest section is less similar than this gets no results.
    search_min_similarity: float = 0.6

    # The agent's model: any Pydantic AI "provider:model" string, or "fake" for the scripted model (free, no key).
    model_agent: str = "fake"
    # One attempt at a model call may take this long, from its start to the last piece of its answer, before it is
    # abandoned and retried.
    model_timeout_seconds: float = 60.0
    # Agent turns one worker runs at once. A conversation never runs two at a time, whatever this is.
    turns_concurrency: int = 20
    # What one turn may use. Reaching a limit ends the turn as "stopped". The time limit also ends a model call
    # that is in progress.
    turn_max_model_calls: int = 12
    turn_max_tool_calls: int = 12
    turn_max_seconds: float = 120.0
    # Connections to Postgres one process may hold, and how long a call waits for a free one before it fails.
    db_pool_size: int = 10
    db_pool_timeout_seconds: float = 30.0
    # After losing the channel that carries stop signals, how long a worker waits before joining it again.
    signals_rejoin_seconds: float = 1.0
    # Elision: in a long conversation, old tool results are sent to the model as short markers. See context/elision.py.
    # The two limits depend on the model, so they are a map from the model's name (as in MODEL_AGENT) to its numbers,
    # written as JSON. A model with no entry uses "default". trigger_tokens: a decision is taken once the conversation
    # has reached this size; 90,000 is just under where Claude Haiku 5.5's price per token rises. min_freed_tokens:
    # results are replaced only if that frees at least this, because replacing makes the provider rebuild its cache.
    elision_limits: str = '{"default": {"trigger_tokens": 90000, "min_freed_tokens": 20000}}'
    # Which tools' results may be replaced: "all" for every tool with a rule, or names separated by commas. Empty: none.
    elision_tools: str = "all"
    # The most recent results that could be replaced, and are kept.
    elision_keep_recent_results: int = 3
    # A result shorter than this is left alone. A marker is about 125 characters, so replacing at least halves a result.
    elision_min_result_characters: int = 250
    # For estimating what replacing would free: a provider counts tokens for a whole call, not for one result.
    # Measured on recorded conversations with Claude Haiku 5.5, whose tool results are dense with IDs and numbers.
    elision_characters_per_token: float = 2.1
    # Compaction: once a conversation is very long, its older turns are sent to the model as one summary, written by a
    # job a turn's end asks for. See context/compaction.py. The limits depend on the model, as elision's do: a map from
    # the model's name to its numbers, with a "default" entry. trigger_tokens: a summary is asked for when a turn ends
    # with the conversation at this size. handoff_tokens: a turn that starts at this size is handed to a person and the
    # model is not called; it is under the 1,000,000 tokens the models in use can be sent.
    compaction_limits: str = '{"default": {"trigger_tokens": 300000, "handoff_tokens": 900000}}'
    # The most recent turns, which are sent whole. A summary covers the turns before them.
    compaction_keep_recent_turns: int = 10
    # The model that writes a summary: a "provider:model" string. Empty: the agent's own model.
    compaction_model: str = ""
    # The most a summarising call may write, in tokens. On a model that reasons before it answers, the reasoning counts.
    compaction_max_summary_tokens: int = 8000
    # One attempt at the summarising call may take this long. It reads far more than a turn's call does.
    compaction_timeout_seconds: float = 120.0
    # Times the summarising model is asked again because its answer did not fit the summary's fields.
    compaction_answer_retries: int = 2
    # Summaries being written at once, across all workers.
    compactions_concurrency: int = 5
    # A summary job that was running when its worker died is carried on this many times, then left for a person.
    compaction_max_recovery_attempts: int = 5

    # Times a reply may be sent back to the model because its references did not check out.
    reply_max_retries: int = 2
    # Failed identification attempts allowed in one conversation.
    identify_max_failures: int = 3
    # The scripted model waits this long before answering a message containing "slow". For failure tests.
    fake_slow_seconds: float = 0.0

    # The policy's "current time". Business rules use it; see clock.py.
    scenario_now: str = "2025-02-25T12:08:00-05:00"

    @classmethod
    def from_env(cls) -> "Settings":
        """Each field is read from the variable of the same name in capitals, e.g. ``DATABASE_URL``."""
        values: dict[str, Any] = {}
        for field in fields(cls):
            raw = os.environ.get(field.name.upper())
            if raw is not None:
                values[field.name] = type(field.default)(raw)
        return cls(**values)


settings = Settings.from_env()
