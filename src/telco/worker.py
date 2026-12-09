"""The worker process: the only place workflows run.

    python -m telco.worker

On start DBOS looks in Postgres for workflows this executor ID left unfinished
and carries them on. Then it takes new jobs from the queues.
"""

from __future__ import annotations

import asyncio
import logging
import signal

from dbos import DBOS

from . import db
from .config import settings
from .observability import logs, tracing
from .runtime import PAYMENTS_QUEUE, TURNS_QUEUE, dbos_config

log = logging.getLogger("telco.worker")


async def main() -> None:
    logs.configure("worker")
    traces = tracing.configure("worker", models=True)
    db.apply_schema()
    DBOS(config=dbos_config(settings))
    from .agent import turn  # noqa: F401 - importing registers the workflows
    from .payments import workflows

    DBOS.listen_queues([PAYMENTS_QUEUE, TURNS_QUEUE])
    # Launched from inside the event loop, so DBOS runs workflows on this loop.
    DBOS.launch()
    await DBOS.register_queue_async(PAYMENTS_QUEUE, global_concurrency=settings.payments_concurrency, polling_interval_sec=0.2)
    # Partitioned by conversation, one at a time: a conversation's next turn starts when its current one has ended.
    await DBOS.register_queue_async(
        TURNS_QUEUE, partition_concurrency=1, worker_concurrency=settings.turns_concurrency, polling_interval_sec=0.2
    )
    await DBOS.apply_schedules_async(
        [{"schedule_name": "sweep-payment-requests", "workflow_fn": workflows.sweep_payment_requests, "schedule": settings.sweep_schedule}]
    )
    log.info("worker ready", extra={"executor_id": settings.executor_id, "queues": [PAYMENTS_QUEUE, TURNS_QUEUE], "model": settings.model_agent, "traces": str(traces)})

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(signum, stop.set)
    await stop.wait()
    log.info("worker stopping")
    DBOS.destroy()
    db.close()


if __name__ == "__main__":
    asyncio.run(main())
