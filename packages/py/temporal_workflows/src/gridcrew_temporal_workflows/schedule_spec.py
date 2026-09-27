"""Pure conversion from a frozen GridCrew Schedule revision to Temporal types."""

from __future__ import annotations

from datetime import timedelta

from gridcrew_contracts import (
    DailyScheduleTiming,
    IntervalScheduleTiming,
    ScheduleSpecInput,
)
from temporalio.client import (
    ScheduleCalendarSpec,
    ScheduleIntervalSpec,
    ScheduleOverlapPolicy,
    SchedulePolicy,
    ScheduleRange,
    ScheduleSpec,
)


def temporal_schedule_spec(value: ScheduleSpecInput) -> ScheduleSpec:
    if isinstance(value.timing, IntervalScheduleTiming):
        intervals = [ScheduleIntervalSpec(every=timedelta(seconds=value.timing.every_seconds))]
        calendars: list[ScheduleCalendarSpec] = []
    elif isinstance(value.timing, DailyScheduleTiming):
        intervals = []
        calendars = [
            ScheduleCalendarSpec(
                second=[ScheduleRange(0)],
                minute=[ScheduleRange(value.timing.minute)],
                hour=[ScheduleRange(value.timing.hour)],
            )
        ]
    else:
        raise ValueError("unsupported Schedule timing")
    return ScheduleSpec(
        intervals=intervals,
        calendars=calendars,
        time_zone_name=value.time_zone,
        start_at=value.start_at,
        end_at=value.end_at,
    )


def temporal_schedule_policy(value: ScheduleSpecInput) -> SchedulePolicy:
    overlap = {
        "skip": ScheduleOverlapPolicy.SKIP,
        "buffer_one": ScheduleOverlapPolicy.BUFFER_ONE,
    }[value.overlap_policy]
    return SchedulePolicy(
        overlap=overlap,
        catchup_window=timedelta(seconds=value.catchup_window_seconds),
    )
