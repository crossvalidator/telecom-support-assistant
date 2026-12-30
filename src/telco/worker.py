"""The worker process: the only place workflows run.

    python -m telco.worker

On start DBOS looks in Postgres for workflows this executor ID left unfinished
and carries them on. Then it takes new jobs from the queues.
"""

from __future__ import annotations

import asyncio
import logging
import signal
from pathlib import Path

from dbos import DBOS

from . import db
from .config import settings
from .knowledge import reranking
from .observability import logs, tracing
from .runtime import COMPACTIONS_QUEUE, PAYMENTS_QUEUE, TURNS_QUEUE, dbos_config

log = logging.getLogger("telco.worker")

# Written once the worker can take work. Docker Compose's health check looks for it, so `make up` fails
# if the worker dies while starting (a real model with no key, for example) instead of reporting success.
READY_FILE = Path("/tmp/worker-ready")


async def main() -> None:
    READY_FILE.unlink(missing_ok=True)  # a restarted container must not look ready before it is
    logs.configure("worker")
    traces = tracing.configure("worker", models=True)
    await db.apply_schema()
    DBOS(config=dbos_config(settings))
    from .agent import summary, turn  # importing registers the workflows, and this agent's summary  # noqa: F401
    from .context import compacting  # noqa: F401
    from .payments import workflows

    DBOS.listen_queues([PAYMENTS_QUEUE, TURNS_QUEUE, COMPACTIONS_QUEUE])
    # Launched from inside the event loop, so DBOS runs workflows on this loop.
    DBOS.launch()
    await DBOS.register_queue_async(PAYMENTS_QUEUE, global_concurrency=settings.payments_concurrency, polling_interval_sec=0.2)
    # Partitioned by conversation, one at a time: a conversation's next turn starts when its current one has ended.
    await DBOS.register_queue_async(
        TURNS_QUEUE, partition_concurrency=1, worker_concurrency=settings.turns_concurrency, polling_interval_sec=0.2
    )
    # Summaries never take a turn's place: they have a queue and a limit of their own.
    await DBOS.register_queue_async(COMPACTIONS_QUEUE, global_concurrency=settings.compactions_concurrency, polling_interval_sec=0.2)
    await DBOS.apply_schedules_async(
        [{"schedule_name": "sweep-payment-requests", "workflow_fn": workflows.sweep_payment_requests, "schedule": settings.sweep_schedule}]
    )
    # Told of a request to stop a turn, so a reply stops at once and not at the turn's next look at its row.
    stops = asyncio.create_task(turn.watch_for_stops())
    # The reranker's model file is read now, so the first search does not wait for it. Search works without it.
    if reranking.model_name():
        try:
            await asyncio.to_thread(reranking.load)
        except Exception:
            log.warning("the reranker could not be loaded; search will keep the merged order", exc_info=True)
    log.info("worker ready", extra={"executor_id": settings.executor_id, "queues": [PAYMENTS_QUEUE, TURNS_QUEUE, COMPACTIONS_QUEUE], "model": settings.model_agent, "traces": str(traces)})
    READY_FILE.touch()

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(signum, stop.set)
    await stop.wait()
    log.info("worker stopping")
    stops.cancel()
    DBOS.destroy()
    await db.close()


if __name__ == "__main__":
    asyncio.run(main())
