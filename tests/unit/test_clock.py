from datetime import date

from telco import clock


def test_scenario_clock_defaults_to_the_policy_time():
    now = clock.scenario_now()
    assert now.isoformat() == "2025-02-25T12:08:00-05:00"
    assert clock.scenario_today() == date(2025, 2, 25)
