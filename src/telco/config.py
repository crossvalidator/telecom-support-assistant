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
