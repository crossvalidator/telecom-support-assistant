"""The scenario's clock.

The seed data and the policy assume a fixed "now": 2025-02-25 12:08 EST.
Business rules (is a contract over, is a card expired) read the time from
here, so they give the answers the data was written for. Operational
timestamps (when a row was written, when a request expires) use real time.
"""

from __future__ import annotations

from datetime import date, datetime

from .config import settings


def scenario_now() -> datetime:
    return datetime.fromisoformat(settings.scenario_now)


def scenario_today() -> date:
    return scenario_now().date()
