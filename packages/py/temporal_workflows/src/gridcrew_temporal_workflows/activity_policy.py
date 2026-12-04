"""Frozen S0 Activity budgets, with explicit legacy History compatibility."""

from datetime import timedelta
from typing import Literal, NotRequired, TypedDict

from temporalio.common import RetryPolicy

ActivityCategory = Literal["verification", "projection", "artifact"]


class ActivityOptions(TypedDict):
    schedule_to_close_timeout: timedelta
    start_to_close_timeout: timedelta
    retry_policy: RetryPolicy
    heartbeat_timeout: NotRequired[timedelta]


def activity_options(
    category: ActivityCategory, *, hardened: bool, legacy_heartbeat: bool = False
) -> ActivityOptions:
    """Do not call patched here: each Workflow records its own stable marker."""
    start, schedule, attempts = (20, 120, 5)
    if category == "artifact":
        start, schedule = 120, 300
    if hardened:
        start, schedule, attempts = {
            "verification": (10, 30, 3),
            "projection": (15, 60, 5),
            "artifact": (60, 300, 4),
        }[category]
    options: ActivityOptions = {
        "start_to_close_timeout": timedelta(seconds=start),
        "schedule_to_close_timeout": timedelta(seconds=schedule),
        "retry_policy": RetryPolicy(
            initial_interval=timedelta(seconds=1),
            backoff_coefficient=2,
            maximum_interval=timedelta(seconds=10),
            maximum_attempts=attempts,
            non_retryable_error_types=[
                "GridCrewAuthorizationDenied",
                "GridCrewChecksumMismatch",
                "GridCrewInvalidTaskFact",
                "GridCrewUnsupportedMediaType",
            ],
        ),
    }
    if category == "artifact":
        options["heartbeat_timeout"] = timedelta(seconds=10)
    elif legacy_heartbeat:
        # Cancellation reaches an in-flight Activity through its heartbeats.
        # This remains needed even when its start/schedule budgets get shorter.
        options["heartbeat_timeout"] = timedelta(seconds=5)
    return options
