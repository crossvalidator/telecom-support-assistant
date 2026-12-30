"""For the tests of a shortened conversation."""

import asyncio

import pytest

from telco import db


@pytest.fixture(autouse=True)
async def nothing_left_running():
    """After each test, wait for its turns and summary jobs to end.

    The end of a turn can ask for a summary, and the job outlives the test
    that caused it. The next test puts every table back to its seed state,
    which must not happen under a job that is about to save.
    """
    yield
    for _ in range(300):
        left = await db.query_one(
            "SELECT count(*) AS n FROM dbos.workflow_status WHERE status IN ('ENQUEUED', 'PENDING') AND name IN ('agent_turn', 'compact_conversation')"
        )
        if not left["n"]:
            return
        await asyncio.sleep(0.05)
