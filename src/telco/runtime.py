"""How this project configures DBOS, shared by the worker and by clients."""

from __future__ import annotations

import base64
import json
import pickle
from typing import Any

from dbos import DBOSConfig
from dbos._serialization import Serializer

from .config import Settings

PAYMENTS_QUEUE = "payments"
# Agent turns. Partitioned by conversation with a limit of one, so a conversation runs one turn at a time.
TURNS_QUEUE = "turns"
# Summaries of long conversations. Not partitioned: a job is queued with its conversation as its deduplication ID,
# which gives one unfinished job per conversation, and DBOS does not allow that on a partitioned queue.
COMPACTIONS_QUEUE = "compactions"


def _plain(value: Any) -> bool:
    """True if ``value`` survives a round trip through JSON unchanged."""
    if value is None or isinstance(value, (str, bool, int, float)):
        return True
    if isinstance(value, list):
        return all(_plain(item) for item in value)
    if isinstance(value, dict):
        return all(isinstance(k, str) and _plain(v) for k, v in value.items())
    return False


class ReadableSerializer(Serializer):
    """Store plain data as JSON so the DBOS tables can be read with SQL.

    DBOS's default stores everything as pickled bytes, which hides what each
    step returned. Here anything made of dicts, lists, strings and numbers is
    stored as ``json:{...}``. Everything else (mostly exceptions) falls back to
    pickle so it comes back as exactly the same object.
    """

    def name(self) -> str:
        return "telco_json"

    def serialize(self, data: Any) -> str:
        # Workflow inputs arrive as {"args": (tuple), "kwargs": {...}}.
        if (
            isinstance(data, dict)
            and set(data) == {"args", "kwargs"}
            and isinstance(data["args"], tuple)
            and _plain(list(data["args"]))
            and _plain(data["kwargs"])
        ):
            return "json:" + json.dumps({"$inputs": {"args": list(data["args"]), "kwargs": data["kwargs"]}})
        if _plain(data) and not (isinstance(data, dict) and "$inputs" in data):
            return "json:" + json.dumps(data)
        return "pickle:" + base64.b64encode(pickle.dumps(data)).decode()

    def deserialize(self, serialized_data: str) -> Any:
        kind, _, payload = serialized_data.partition(":")
        if kind == "json":
            value = json.loads(payload)
            if isinstance(value, dict) and "$inputs" in value:
                inputs = value["$inputs"]
                return {"args": tuple(inputs["args"]), "kwargs": inputs["kwargs"]}
            return value
        if kind == "pickle":
            return pickle.loads(base64.b64decode(payload))  # noqa: S301 - our own database
        raise ValueError(f"unknown serialization prefix: {kind!r}")


SERIALIZER = ReadableSerializer()


def dbos_config(settings: Settings) -> DBOSConfig:
    return {
        "name": "telco",
        # DBOS keeps its tables in the schema "dbos" of the same database as ours.
        "system_database_url": settings.database_url,
        "executor_id": settings.executor_id,
        "serializer": SERIALIZER,
        "log_level": "WARNING",
        # A span per workflow and per step, through whatever observability/tracing.py set up.
        "enable_otlp": True,
    }
