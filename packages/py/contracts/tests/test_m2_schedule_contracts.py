"""S4 Schedule boundaries reject unsafe cadence, windows, and risk settings."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from gridcrew_contracts import (
    CreateScheduleRequest,
    ScheduleBackfillRequest,
    ScheduleSpecInput,
    ScheduleTaskTemplate,
)
from pydantic import ValidationError


def _spec(**overrides: object) -> dict[str, object]:
    return {
        "timing": {"kind": "interval", "every_seconds": 3600},
        "time_zone": "Asia/Shanghai",
        "start_at": datetime(2026, 9, 24, tzinfo=UTC),
        "end_at": datetime(2026, 9, 25, tzinfo=UTC),
        "overlap_policy": "skip",
        "catchup_window_seconds": 300,
        "max_backfill_occurrences": 10,
        **overrides,
    }


def _template(**overrides: object) -> dict[str, object]:
    return {
        "goal": "Verify uploaded file",
        "risk_level": "low",
        "artifact_id": uuid4(),
        "artifact_version": 1,
        "expected_checksum": "a" * 64,
        **overrides,
    }


def test_schedule_contract_accepts_bounded_interval_and_daily_calendar() -> None:
    interval = ScheduleSpecInput.model_validate(_spec())
    daily = ScheduleSpecInput.model_validate(
        _spec(timing={"kind": "daily", "hour": 9, "minute": 30}, time_zone="America/New_York")
    )
    assert interval.timing.kind == "interval"
    assert daily.timing.kind == "daily"
    assert daily.time_zone == "America/New_York"


@pytest.mark.parametrize(
    "unsafe",
    [
        {"timing": {"kind": "interval", "every_seconds": 1}},
        {"timing": {"kind": "daily", "hour": 24, "minute": 0}},
        {"time_zone": "Unknown/Not_A_Zone"},
        {"start_at": datetime(2026, 9, 24)},
        {"end_at": datetime(2026, 9, 24, tzinfo=UTC)},
        {"overlap_policy": "allow_all"},
        {"overlap_policy": "buffer_all"},
        {"catchup_window_seconds": 86401},
        {"max_backfill_occurrences": 101},
    ],
)
def test_schedule_contract_rejects_unsafe_spec(unsafe: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        ScheduleSpecInput.model_validate(_spec(**unsafe))


def test_schedule_contract_keeps_service_identity_and_input_version_explicit() -> None:
    request = CreateScheduleRequest.model_validate(
        {
            "business_key": "hourly-file-check",
            "workspace_id": uuid4(),
            "employee_release_id": uuid4(),
            "service_principal_id": uuid4(),
            "spec": _spec(),
            "task_template": _template(),
            "reason": "Recurring acceptance run",
        }
    )
    assert request.spec.overlap_policy == "skip"
    assert request.task_template.artifact_version == 1


def test_schedule_contract_rejects_unapproved_high_risk_task() -> None:
    with pytest.raises(ValidationError):
        ScheduleTaskTemplate.model_validate(_template(risk_level="high"))
    with pytest.raises(ValidationError):
        ScheduleTaskTemplate.model_validate(
            _template(require_approval=True, approver_principal_id=None)
        )


def test_schedule_backfill_requires_ordered_offset_aware_window() -> None:
    now = datetime.now(UTC)
    accepted = ScheduleBackfillRequest(
        expected_version=1,
        reason="Replay one missed occurrence",
        start_at=now - timedelta(minutes=1),
        end_at=now,
    )
    assert accepted.start_at < accepted.end_at
    with pytest.raises(ValidationError):
        ScheduleBackfillRequest(
            expected_version=1,
            reason="Invalid",
            start_at=now,
            end_at=now,
        )
    with pytest.raises(ValidationError):
        ScheduleBackfillRequest(
            expected_version=1,
            reason="Naive",
            start_at=datetime.now(),
            end_at=datetime.now() + timedelta(minutes=1),
        )
