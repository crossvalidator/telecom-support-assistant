"""Test-wide environment. Runs before any ``telco`` module is imported, so the
test process and every process it starts point at the test databases.

Inside Compose (`make test`) the variables are already set to the service
names. The defaults here are for running pytest on the host against the
Compose Postgres and Redis.
"""

import os

os.environ.setdefault("DATABASE_URL", "postgresql://postgres:postgres@localhost:5450/platform_test")
os.environ.setdefault("REDIS_URL", "redis://localhost:6395/1")
os.environ.pop("LOG_DIR", None)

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
