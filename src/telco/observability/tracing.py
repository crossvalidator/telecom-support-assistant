"""One trace per request, set up through the Logfire library.

A trace is a tree of timed "spans" in the OpenTelemetry format. One customer
message makes one tree, across three processes:

    POST /conversations/{id}/messages      the API (FastAPI)
      agent_turn                           the workflow, in the worker (DBOS)
        chat fake-agent                    a model call (Pydantic AI)
        running tool: send_payment_request   a tool call (Pydantic AI)
          request_payment                  the payment workflow and its steps (DBOS)

The settle workflow adds the call to the payment provider (httpx) and the
provider answering it (FastAPI).

The trace crosses each boundary as plain text. API to worker: the API hands
the current trace to ``enqueue``, DBOS saves it with the job and the worker
reads it back, also after a crash. Worker to provider: a ``traceparent`` HTTP
header.

Where spans go depends only on the environment:

* ``LOG_DIR`` set: appended to ``$LOG_DIR/traces.jsonl``, one JSON object per
  line. Every span carries the conversation and turn IDs bound for logging, so
  ``grep <turn-id> logs/*.jsonl`` finds a turn's spans next to its log lines.
* ``LOGFIRE_TOKEN`` set: also sent to the Logfire cloud. Without a token
  nothing leaves the machine; that is the default.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any, Sequence

from opentelemetry.context import Context
from opentelemetry.sdk.trace import ReadableSpan, Span, SpanProcessor
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult

from . import logs


class FileExporter(SpanExporter):
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        lines = []
        for span in spans:
            parent = span.parent
            lines.append(
                json.dumps(
                    {
                        "trace_id": f"{span.context.trace_id:032x}",
                        "span_id": f"{span.context.span_id:016x}",
                        "parent_id": f"{parent.span_id:016x}" if parent else None,
                        "name": span.name,
                        "service": span.resource.attributes.get("service.name"),
                        "start": span.start_time / 1e9 if span.start_time else None,
                        "ms": round((span.end_time - span.start_time) / 1e6, 1) if span.end_time and span.start_time else None,
                        "status": span.status.status_code.name,
                        "attributes": dict(span.attributes or {}),
                    },
                    default=str,
                )
            )
        with self._lock, open(self.path, "a") as file:
            file.write("\n".join(lines) + "\n")
        return SpanExportResult.SUCCESS


class StampIds(SpanProcessor):
    """Add the IDs bound for logging (conversation, turn, payment request) to every span as it starts."""

    def on_start(self, span: Span, parent_context: Context | None = None) -> None:
        for key, value in logs.bound().items():
            if key.endswith("_id"):
                span.set_attribute(f"telco.{key}", str(value))


def configure(process: str, *, models: bool = False) -> Path | None:
    """Turn tracing on in this process. Returns the trace file, or ``None`` if there is none.

    ``models`` adds a span per model call and tool call; only the worker runs those.
    """
    import logfire  # imported here so a process that never traces does not load it

    processors: list[SpanProcessor] = [StampIds()]
    log_dir = os.environ.get("LOG_DIR")
    path = Path(log_dir) / "traces.jsonl" if log_dir else None
    if path:
        path.parent.mkdir(parents=True, exist_ok=True)
        # "Simple" writes each span the moment it ends, so a killed worker leaves its finished spans behind.
        processors.append(SimpleSpanProcessor(FileExporter(path)))
    logfire.configure(
        send_to_logfire="if-token-present",
        service_name=f"telco-{process}",
        console=False,  # our own JSON lines are the console output
        distributed_tracing=True,  # join the trace a caller sends in a ``traceparent`` header
        additional_span_processors=processors,
    )
    if models:
        logfire.instrument_pydantic_ai()
    # A span per outgoing HTTP call, and a ``traceparent`` header on it. Headers and bodies are not recorded.
    logfire.instrument_httpx()
    return path


def instrument_app(app: Any) -> None:
    """A span per incoming request to a FastAPI app, except health checks and event streams."""
    import logfire

    logfire.instrument_fastapi(app, excluded_urls="/health,.*/events")
