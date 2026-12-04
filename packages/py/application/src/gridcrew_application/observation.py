"""Read-only observation inputs, never commands or execution decisions."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

DISPATCH_KINDS = (
    "start",
    "update",
    "signal",
    "schedule_control",
    "evaluation",
    "publication",
    "calibration",
)
DISPATCH_STATUSES = (
    "pending",
    "leased",
    "acknowledged",
    "rejected",
    "outcome_unknown",
    "quarantined",
)


@dataclass(frozen=True, slots=True)
class DispatchObservation:
    kind: str
    status: str
    count: int
    oldest_age_seconds: float | None


@dataclass(frozen=True, slots=True)
class RunObservationTarget:
    tenant_id: UUID
    task_id: UUID
    namespace: str
    workflow_id: str
    run_id: str
    generation: int
    current: bool
    close_status: str | None
    projection_generation: int | None
    projection_sequence: int | None


@dataclass(frozen=True, slots=True)
class ScheduleObservationTarget:
    tenant_id: UUID
    schedule_id: UUID
    temporal_schedule_id: str


@dataclass(frozen=True, slots=True)
class ObservationInputs:
    observed_at: datetime
    dispatch: tuple[DispatchObservation, ...]
    runs: tuple[RunObservationTarget, ...]
    schedules: tuple[ScheduleObservationTarget, ...]
    runs_complete: bool
    schedules_complete: bool


class ExecutionObservationReader(Protocol):
    async def read(
        self, namespace: str, *, max_runs: int, max_schedules: int
    ) -> ObservationInputs: ...
