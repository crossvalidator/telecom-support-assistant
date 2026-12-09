"""Structured JSON logging shared by every process.

One JSON object per line, to the console and to ``$LOG_DIR/<process>.jsonl``.
The file matters for failure tests: a killed worker leaves its last lines behind.

Fields bound with ``bind(...)`` (conversation_id, turn_id, step, attempt, ...)
are added to every line logged from the same async task, so call sites stay short.
"""

from __future__ import annotations

import contextvars
import json
import logging
import os
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

_context: contextvars.ContextVar[dict[str, Any]] = contextvars.ContextVar("log_context", default={})

# Attributes every LogRecord has; anything else was passed through ``extra=``.
_STANDARD = set(logging.LogRecord("", 0, "", 0, "", (), None).__dict__) | {"message", "asctime", "taskName"}


class JsonFormatter(logging.Formatter):
    def __init__(self, process: str) -> None:
        super().__init__()
        self.process = process

    def format(self, record: logging.LogRecord) -> str:
        line: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "process": self.process,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        line.update(_context.get())
        line.update({k: v for k, v in record.__dict__.items() if k not in _STANDARD})
        if record.exc_info:
            line["exc"] = self.formatException(record.exc_info)
        return json.dumps(line, default=str)


@contextmanager
def bind(**fields: Any) -> Iterator[None]:
    """Add fields to every log line inside the block (and any tasks it awaits)."""
    token = _context.set({**_context.get(), **fields})
    try:
        yield
    finally:
        _context.reset(token)


def bound() -> dict[str, Any]:
    """The fields bound in the current task. Tracing stamps the IDs among them on every span."""
    return _context.get()


def configure(process: str, *, log_dir: str | None = None, level: str = "INFO") -> None:
    """Set up the root logger. Safe to call more than once."""
    formatter = JsonFormatter(process)
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    log_dir = log_dir if log_dir is not None else os.environ.get("LOG_DIR")
    if log_dir:
        Path(log_dir).mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(Path(log_dir) / f"{process}.jsonl"))
    root = logging.getLogger()
    for old in list(root.handlers):
        root.removeHandler(old)
    for handler in handlers:
        handler.setFormatter(formatter)
        root.addHandler(handler)
    root.setLevel(level)
    # uvicorn sets up its own handlers, which print plain text to the container's output only. Send its
    # messages (start-up problems, an exception inside a request) through ours, so they are in the JSON logs.
    for name in ("uvicorn", "uvicorn.error"):
        server = logging.getLogger(name)
        server.handlers.clear()
        server.propagate = True
    # uvicorn's access log duplicates our own per-request line.
    logging.getLogger("uvicorn.access").disabled = True
