"""GridCrew Schedule fields map to exactly the allowed Temporal policies."""

from datetime import UTC, datetime, timedelta

from gridcrew_contracts import ScheduleSpecInput
from gridcrew_dispatcher.schedule_spec import temporal_schedule_policy, temporal_schedule_spec
from gridcrew_persistence.schedules import _is_automatic_slot
from temporalio.client import ScheduleOverlapPolicy


def test_interval_contract_maps_to_bounded_temporal_interval() -> None:
    value = ScheduleSpecInput.model_validate(
        {
            "timing": {"kind": "interval", "every_seconds": 900},
            "time_zone": "UTC",
            "start_at": datetime(2026, 9, 24, tzinfo=UTC),
            "end_at": datetime(2026, 9, 25, tzinfo=UTC),
        }
    )
    temporal = temporal_schedule_spec(value)
    assert temporal.intervals[0].every == timedelta(minutes=15)
    assert temporal.calendars == []
    assert temporal.time_zone_name == "UTC"
    assert temporal.start_at == value.start_at
    assert temporal.end_at == value.end_at
    policy = temporal_schedule_policy(value)
    assert policy.overlap == ScheduleOverlapPolicy.SKIP
    assert policy.catchup_window == timedelta(minutes=5)


def test_daily_contract_maps_to_timezone_calendar_and_buffer_one() -> None:
    value = ScheduleSpecInput.model_validate(
        {
            "timing": {"kind": "daily", "hour": 9, "minute": 30},
            "time_zone": "Asia/Shanghai",
            "overlap_policy": "buffer_one",
            "catchup_window_seconds": 600,
        }
    )
    temporal = temporal_schedule_spec(value)
    assert temporal.intervals == []
    assert len(temporal.calendars) == 1
    assert temporal.calendars[0].hour[0].start == 9
    assert temporal.calendars[0].minute[0].start == 30
    assert temporal.calendars[0].second[0].start == 0
    assert temporal.time_zone_name == "Asia/Shanghai"
    policy = temporal_schedule_policy(value)
    assert policy.overlap == ScheduleOverlapPolicy.BUFFER_ONE
    assert policy.catchup_window == timedelta(minutes=10)


def test_manual_second_allocator_reserves_automatic_slots() -> None:
    interval = ScheduleSpecInput.model_validate(
        {"timing": {"kind": "interval", "every_seconds": 61}, "time_zone": "UTC"}
    )
    epoch = datetime(2026, 9, 24, tzinfo=UTC)
    interval_slot = epoch + timedelta(seconds=-(int(epoch.timestamp()) % 61))
    assert _is_automatic_slot(interval, interval_slot)
    assert not _is_automatic_slot(interval, interval_slot + timedelta(seconds=1))
    daily = ScheduleSpecInput.model_validate(
        {"timing": {"kind": "daily", "hour": 9, "minute": 30}, "time_zone": "UTC"}
    )
    assert _is_automatic_slot(daily, epoch)
    assert not _is_automatic_slot(daily, epoch + timedelta(seconds=1))
