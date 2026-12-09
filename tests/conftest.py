"""Test-wide environment. Runs before any ``telco`` module is imported, so the
test process and every process it starts point at the test databases.

Inside Compose (`make test`) the variables are already set to the service
names. The defaults here are for running pytest on the host against the
Compose Postgres and Redis.
"""

import os

os.environ.setdefault("DATABASE_URL", "postgresql://postgres:postgres@localhost:5450/platform_test")
os.environ.setdefault("REDIS_URL", "redis://localhost:6395/1")
os.environ.setdefault("PROVIDER_DATABASE_URL", "postgresql://postgres:postgres@localhost:5450/provider_test")
os.environ.pop("LOG_DIR", None)

from tests import harness  # noqa: E402

# Chosen before any telco module is imported, so the settings every process reads agree on it.
os.environ["PROVIDER_BASE_URL"] = f"http://127.0.0.1:{harness.free_port()}"
# Short, so a test of "the provider hangs" takes a second, not five.
os.environ.setdefault("PROVIDER_HTTP_TIMEOUT_SECONDS", "1.0")

import httpx  # noqa: E402
import pytest  # noqa: E402


@pytest.fixture(scope="session")
def schema():
    """The tables exist. Created once for the whole test run."""
    from telco import db

    db.apply_schema()
    yield
    db.close()


@pytest.fixture
def seeded(schema):
    """Every table back to its seed state before the test."""
    from telco import seed

    seed.seed(reset=True)


@pytest.fixture(scope="session")
def provider_process():
    """The mock payment provider, as a real process, shared by the whole test run."""
    process = harness.start_provider(os.environ["PROVIDER_BASE_URL"])
    yield process
    process.stop()


@pytest.fixture
async def provider(provider_process):
    """HTTP client for the mock provider: no charges and no faults before each test."""
    async with httpx.AsyncClient(base_url=os.environ["PROVIDER_BASE_URL"], timeout=10) as client:
        await client.post("/admin/reset")
        yield client
        await client.delete("/admin/faults")
