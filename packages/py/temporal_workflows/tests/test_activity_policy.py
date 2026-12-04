from datetime import timedelta

import pytest
from gridcrew_temporal_workflows.activity_policy import ActivityCategory, activity_options


@pytest.mark.parametrize(
    ("category", "start", "schedule", "attempts"),
    [("verification", 10, 30, 3), ("projection", 15, 60, 5), ("artifact", 60, 300, 4)],
)
def test_frozen_activity_budgets(
    category: ActivityCategory, start: int, schedule: int, attempts: int
) -> None:
    options = activity_options(category, hardened=True, legacy_heartbeat=True)
    assert options["start_to_close_timeout"] == timedelta(seconds=start)
    assert options["schedule_to_close_timeout"] == timedelta(seconds=schedule)
    assert options["retry_policy"].maximum_attempts == attempts
    assert options["retry_policy"].initial_interval == timedelta(seconds=1)
    assert options["retry_policy"].maximum_interval == timedelta(seconds=10)
    if category == "artifact":
        assert options["heartbeat_timeout"] == timedelta(seconds=10)
    else:
        assert options["heartbeat_timeout"] == timedelta(seconds=5)


def test_legacy_budgets_are_preserved_for_replay() -> None:
    for category in ("verification", "projection", "artifact"):
        options = activity_options(category, hardened=False, legacy_heartbeat=True)
        assert options["retry_policy"].maximum_attempts == 5
        assert options["start_to_close_timeout"].total_seconds() == (
            120 if category == "artifact" else 20
        )
        assert options["schedule_to_close_timeout"].total_seconds() == (
            300 if category == "artifact" else 120
        )
        assert options["heartbeat_timeout"].total_seconds() == (10 if category == "artifact" else 5)
