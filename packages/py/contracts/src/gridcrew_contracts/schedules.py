"""M2 S4 Schedule configuration, control, and occurrence contracts."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, TypeAdapter, model_validator

from gridcrew_contracts.base import ContractModel
from gridcrew_contracts.execution import TaskRiskLevel
from gridcrew_contracts.formal_tasks import CreateFormalTaskRequest


class IntervalScheduleTiming(ContractModel):
    kind: Literal["interval"] = "interval"
    every_seconds: int = Field(ge=60, le=86400)


class DailyScheduleTiming(ContractModel):
    kind: Literal["daily"] = "daily"
    hour: int = Field(ge=0, le=23)
    minute: int = Field(ge=0, le=59)


ScheduleTiming = Annotated[
    IntervalScheduleTiming | DailyScheduleTiming,
    Field(discriminator="kind"),
]


class ScheduleSpecInput(ContractModel):
    schema_version: Literal[1] = 1
    timing: ScheduleTiming
    time_zone: str = Field(min_length=1, max_length=128)
    start_at: datetime | None = None
    end_at: datetime | None = None
    overlap_policy: Literal["skip", "buffer_one"] = "skip"
    catchup_window_seconds: int = Field(default=300, ge=60, le=86400)
    max_backfill_occurrences: int = Field(default=10, ge=0, le=100)

    @model_validator(mode="after")
    def validate_window_and_zone(self) -> ScheduleSpecInput:
        try:
            ZoneInfo(self.time_zone)
        except (ZoneInfoNotFoundError, ValueError) as error:
            raise ValueError("time_zone must be a known IANA zone") from error
        if self.start_at is not None and self.start_at.utcoffset() is None:
            raise ValueError("start_at must include a UTC offset")
        if self.end_at is not None and self.end_at.utcoffset() is None:
            raise ValueError("end_at must include a UTC offset")
        if self.start_at is not None and self.end_at is not None and self.end_at <= self.start_at:
            raise ValueError("end_at must be after start_at")
        return self


class ScheduleTaskTemplate(ContractModel):
    schema_version: Literal[1] = 1
    goal: str = Field(min_length=1, max_length=2000)
    risk_level: TaskRiskLevel
    artifact_id: UUID
    artifact_version: int = Field(ge=1)
    expected_checksum: str = Field(pattern="^[0-9a-f]{64}$")
    require_approval: bool = False
    approver_principal_id: UUID | None = None
    escalation_principal_id: UUID | None = None

    @model_validator(mode="after")
    def validate_approval(self) -> ScheduleTaskTemplate:
        if self.risk_level in {"high", "critical"} and not self.require_approval:
            raise ValueError("high-risk scheduled tasks require approval")
        if self.require_approval and self.approver_principal_id is None:
            raise ValueError("approval-gated scheduled tasks require an approver")
        if not self.require_approval and (
            self.approver_principal_id is not None or self.escalation_principal_id is not None
        ):
            raise ValueError("approval principals require approval-gated tasks")
        return self


class CreateScheduleRequest(ContractModel):
    business_key: str = Field(min_length=1, max_length=128, pattern="^[a-z0-9][a-z0-9-]*$")
    workspace_id: UUID
    employee_release_id: UUID
    service_principal_id: UUID
    spec: ScheduleSpecInput
    task_template: ScheduleTaskTemplate
    reason: str = Field(min_length=1, max_length=512)


class FormalScheduleTaskTemplate(ContractModel):
    """Server-generated compatible projection plus the exact formal input snapshot."""

    schema_version: Literal[2] = 2
    task: CreateFormalTaskRequest
    goal: str = Field(min_length=1, max_length=2000)
    risk_level: TaskRiskLevel
    artifact_id: UUID
    artifact_version: int = Field(ge=1)
    expected_checksum: str = Field(pattern="^[0-9a-f]{64}$")
    require_approval: bool = False
    approver_principal_id: UUID | None = None
    escalation_principal_id: UUID | None = None

    @model_validator(mode="after")
    def canonical_projection(self) -> FormalScheduleTaskTemplate:
        q = self.task
        if (
            self.goal,
            self.risk_level,
            self.artifact_id,
            self.artifact_version,
            self.expected_checksum,
            self.require_approval,
            self.approver_principal_id,
            self.escalation_principal_id,
        ) != (
            q.goal,
            q.risk_level,
            q.goal_input.artifact_id,
            q.goal_input.artifact_version,
            q.goal_input.checksum,
            q.require_approval,
            q.approver_principal_id,
            q.escalation_principal_id,
        ):
            raise ValueError("Formal Schedule projection differs from its exact task snapshot")
        return self

    @classmethod
    def from_task(cls, q: CreateFormalTaskRequest) -> FormalScheduleTaskTemplate:
        return cls(
            task=q,
            goal=q.goal,
            risk_level=q.risk_level,
            artifact_id=q.goal_input.artifact_id,
            artifact_version=q.goal_input.artifact_version,
            expected_checksum=q.goal_input.checksum,
            require_approval=q.require_approval,
            approver_principal_id=q.approver_principal_id,
            escalation_principal_id=q.escalation_principal_id,
        )


ScheduleInputTemplate = ScheduleTaskTemplate | FormalScheduleTaskTemplate
_schedule_input_template: TypeAdapter[ScheduleInputTemplate] = TypeAdapter(ScheduleInputTemplate)


def parse_schedule_input_template(value: object) -> ScheduleInputTemplate:
    return _schedule_input_template.validate_python(value)


class CreateScheduleRevisionRequest(ContractModel):
    expected_version: int = Field(ge=1)
    spec: ScheduleSpecInput
    task_template: ScheduleTaskTemplate
    reason: str = Field(min_length=1, max_length=512)


class ScheduleVersionCommand(ContractModel):
    expected_version: int = Field(ge=1)
    reason: str = Field(min_length=1, max_length=512)


class ScheduleBackfillRequest(ScheduleVersionCommand):
    start_at: datetime
    end_at: datetime

    @model_validator(mode="after")
    def validate_window(self) -> ScheduleBackfillRequest:
        if self.start_at.utcoffset() is None or self.end_at.utcoffset() is None:
            raise ValueError("backfill dates must include UTC offsets")
        if self.end_at <= self.start_at:
            raise ValueError("backfill end_at must be after start_at")
        return self


class ScheduleRevisionView(ContractModel):
    revision: int = Field(ge=1)
    spec: ScheduleSpecInput
    task_template: ScheduleInputTemplate
    input_digest: str = Field(pattern="^[0-9a-f]{64}$")
    created_by: UUID
    created_at: datetime


class ScheduleView(ContractModel):
    id: UUID
    tenant_id: UUID
    business_key: str
    organization_id: UUID
    workspace_id: UUID
    temporal_schedule_id: str
    employee_release_id: UUID
    service_principal_id: UUID
    status: Literal["paused", "enabled", "deleted"]
    current_revision: ScheduleRevisionView
    version: int = Field(ge=1)
    created_at: datetime
    temporal_sync_status: Literal["pending", "current", "unknown", "drifted"]


class ScheduleList(ContractModel):
    items: list[ScheduleView]
    total: int = Field(ge=0)
    next_cursor: str | None


class ScheduleSyncView(ContractModel):
    schedule_id: UUID
    status: Literal["pending", "current", "unknown", "drifted"]
    binding_status: Literal["paused", "enabled", "deleted"]
    temporal_status: Literal["paused", "enabled", "absent"] | None
    binding_revision: int = Field(ge=1)
    temporal_revision: int | None = None
    observed_at: datetime
    differences: list[str]


class ScheduleControlReceiptView(ContractModel):
    schedule_id: UUID
    command_id: UUID
    operation: Literal[
        "create", "revise", "enable", "pause", "resume", "delete", "trigger", "backfill"
    ]
    status: Literal[
        "pending", "leased", "acknowledged", "rejected", "outcome_unknown", "quarantined"
    ]
    requested_version: int = Field(ge=1)
    temporal_request_id: str
    error_code: str | None = None


class ScheduleOccurrenceView(ContractModel):
    schedule_id: UUID
    occurrence_key: str
    scheduled_at: datetime
    trigger_kind: Literal["scheduled", "manual", "backfill", "retry"]
    task_id: UUID
    workflow_id: str | None
    run_id: str | None
    result: str
    created_at: datetime


class ScheduleOccurrenceList(ContractModel):
    items: list[ScheduleOccurrenceView]
    total: int = Field(ge=0)
    next_cursor: str | None


class ScheduleWorkflowInput(ContractModel):
    schema_version: Literal[1, 2] = 1
    tenant_id: UUID
    schedule_id: UUID
    revision: int = Field(ge=1)


class StartScheduleOccurrenceInput(ScheduleWorkflowInput):
    workflow_id: str = Field(min_length=1, max_length=256)
    run_id: str = Field(min_length=1, max_length=64)


class StartedScheduleOccurrence(ContractModel):
    tenant_id: UUID
    schedule_id: UUID
    occurrence_key: str
    scheduled_at: datetime
    task_id: UUID


class CheckScheduledTaskInput(ContractModel):
    tenant_id: UUID
    schedule_id: UUID
    occurrence_key: str = Field(min_length=1, max_length=256)
    task_id: UUID


class CheckScheduledTaskResult(ContractModel):
    status: Literal[
        "pending", "completed", "failed", "cancelled", "timed_out", "terminated", "rejected"
    ]


class ScheduledWorkflowResult(ContractModel):
    tenant_id: UUID
    schedule_id: UUID
    occurrence_key: str
    task_id: UUID
    task_status: Literal["completed", "failed", "cancelled", "timed_out", "terminated", "rejected"]
