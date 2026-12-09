"""Settings for every process, read once from the environment."""

from __future__ import annotations

import os
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Settings:
    # Our tables (schemas telecom and support) and DBOS's own (schema dbos) share this database.
    database_url: str = "postgresql://postgres:postgres@localhost:5450/platform"
    redis_url: str = "redis://localhost:6395/0"
    data_dir: str = str(Path(__file__).resolve().parents[2] / "data")
    sql_dir: str = str(Path(__file__).resolve().parents[2] / "sql")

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
    # How many sections a search returns to the agent.
    search_top_k: int = 4
    # With no word in common, a query whose closest section is less similar than this gets no results.
    search_min_similarity: float = 0.6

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
