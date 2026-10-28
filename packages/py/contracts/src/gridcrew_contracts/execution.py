"""M2 execution and controlled EmployeeRelease HTTP contracts."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from gridcrew_contracts.base import ContractModel
from gridcrew_contracts.task_agent import TaskAgentBootstrap
from gridcrew_contracts.task_agent_continuation import TaskAgentContinuation
from gridcrew_contracts.task_commands import ApprovalWorkflowOutcome
from gridcrew_contracts.task_publication_recovery import TaskPublicationResolutionReference


class ImportAcceptanceEmployeeReleaseRequest(ContractModel):
    employee_id: UUID
    release_version: int = Field(ge=1)
    policy_references: list[str] = Field(min_length=1, max_length=32)
    reason: str = Field(min_length=1, max_length=512)


class EmployeeReleaseView(ContractModel):
    id: UUID
    tenant_id: UUID
    employee_id: UUID
    release_version: int = Field(ge=1)
    workflow_type: str = Field(min_length=1, max_length=128)
    workflow_build_id: str
    workflow_contract_version: int = Field(ge=1)
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]
    policy_references: list[str]
    dependency_manifest: dict[str, Any]
    checksum: str = Field(pattern="^[0-9a-f]{64}$")
    source_kind: Literal["acceptance_import", "assembly"]
    status: Literal["executable", "revoked"]


class EmployeeReleaseList(ContractModel):
    items: list[EmployeeReleaseView]
    total: int = Field(ge=0)
    next_cursor: str | None


TaskRiskLevel = Literal["low", "medium", "high", "critical"]


class CreateTaskRequest(ContractModel):
    business_key: str = Field(min_length=1, max_length=128, pattern="^[a-z0-9][a-z0-9-]*$")
    workspace_id: UUID
    employee_release_id: UUID
    goal: str = Field(min_length=1, max_length=2000)
    risk_level: TaskRiskLevel
    artifact_id: UUID
    artifact_version: int = Field(ge=1)
    expected_checksum: str = Field(pattern="^[0-9a-f]{64}$")
    require_approval: bool = False
    approver_principal_id: UUID | None = None
    escalation_principal_id: UUID | None = None
    reason: str = Field(min_length=1, max_length=512)


class TaskInputArtifactView(ContractModel):
    artifact_id: UUID
    artifact_version: int = Field(ge=1)
    input_role: Literal["primary", "source"]


class TaskDeliverableView(ContractModel):
    artifact_id: UUID
    artifact_version: int = Field(ge=1)
    relation_type: Literal["verification_result", "agent_result"]
    checksum: str = Field(pattern="^[0-9a-f]{64}$")
    evidence_id: UUID
    delivery_status: Literal["delivered", "abandoned"] = "delivered"
    compensation_operation_id: UUID | None = None


class ExecutionProjectionView(ContractModel):
    state: str
    detail_code: str | None
    namespace: str
    workflow_id: str
    run_id: str
    run_generation: int = Field(ge=1)
    run_sequence: int = Field(ge=1)
    chain_sequence: int = Field(ge=1)
    progress: int = Field(ge=0, le=100)
    source: str
    observed_at: datetime
    synchronized_at: datetime
    sync_status: Literal["current", "stale", "unknown"]


class TaskView(ContractModel):
    id: UUID
    tenant_id: UUID
    business_key: str
    organization_id: UUID
    workspace_id: UUID
    requester_principal_id: UUID
    owner_principal_id: UUID
    employee_release_id: UUID
    goal: str
    risk_level: TaskRiskLevel
    input_manifest: dict[str, Any]
    input_digest: str = Field(pattern="^[0-9a-f]{64}$")
    version: int = Field(ge=1)
    created_at: datetime
    dispatch_id: UUID
    dispatch_status: Literal[
        "pending", "leased", "acknowledged", "rejected", "outcome_unknown", "quarantined"
    ]
    inputs: list[TaskInputArtifactView]
    deliverables: list[TaskDeliverableView]
    execution: ExecutionProjectionView | None


class TaskList(ContractModel):
    items: list[TaskView]
    total: int = Field(ge=0)
    next_cursor: str | None


class TaskTimelineEventView(ContractModel):
    id: UUID
    task_id: UUID
    chain_sequence: int = Field(ge=1)
    run_id: str
    run_generation: int = Field(ge=1)
    run_sequence: int = Field(ge=1)
    event_type: str
    source: str
    occurred_at: datetime
    observed_at: datetime


class TaskTimelineList(ContractModel):
    items: list[TaskTimelineEventView]
    total: int = Field(ge=0)
    next_cursor: str | None


class WorkerBuildObservationView(ContractModel):
    event_id: int = Field(ge=2)
    build_id: str = Field(min_length=1, max_length=256)
    observed_at: datetime


class WorkflowExecutionRunView(ContractModel):
    run_generation: int = Field(ge=1)
    run_id: str
    parent_run_id: str | None
    worker_build_id: str = Field(
        deprecated=True,
        description="Legacy metadata, not native runtime evidence; use worker_build_observations.",
    )
    started_at: datetime
    closed_at: datetime | None
    close_status: str | None
    worker_build_observations: list[WorkerBuildObservationView] = Field(default_factory=list)


class WorkflowExecutionView(ContractModel):
    task_id: UUID
    namespace: str
    workflow_id: str
    workflow_type: Literal["DigitalEmployeeTaskWorkflow"]
    task_queue: str
    first_run_id: str
    current_run_id: str
    current_generation: int = Field(ge=1)
    worker_build_id: str = Field(
        deprecated=True,
        description="Legacy metadata, not native runtime evidence; see each Run's observations.",
    )
    runs: list[WorkflowExecutionRunView]
    workflow_build_id: str | None = Field(
        default=None, description="Immutable EmployeeRelease workflow implementation identity."
    )
    query_status: Literal["not_requested", "available", "unavailable", "closed"] = Field(
        default="not_requested",
        description=(
            "Status of a read-only query of the exact current Run; not a durable projection."
        ),
    )
    live_phase: str | None = Field(
        default=None,
        description="Temporal Query phase; observational only, never a command precondition.",
    )
    query_observed_at: datetime | None = Field(
        default=None, description="UTC time of the live query observation or unavailable attempt."
    )


class TaskRunContinuation(ContractModel):
    """Bounded reference-only state at a completed human-input checkpoint."""

    run_generation: int = Field(ge=2, strict=True)
    parent_run_id: str = Field(min_length=1, max_length=64)
    approval_round: int = Field(ge=2, strict=True)
    input_round: int = Field(ge=1, strict=True)
    approver_principal_id: UUID
    input_digest: str = Field(pattern="^[0-9a-f]{64}$")
    input_revision_id: UUID
    source_checksum: str = Field(pattern="^[0-9a-f]{64}$")
    output_checksum: str = Field(pattern="^[0-9a-f]{64}$")
    output_size_bytes: int = Field(ge=1, le=10485760, strict=True)


class TaskWorkflowInput(ContractModel):
    schema_version: Literal[1] = 1
    tenant_id: UUID
    task_id: UUID
    correlation_id: str
    trace_id: str
    # Internal only: allocated by the owning Workflow, never accepted by Task APIs.
    projection_sequence: int | None = Field(
        default=None, ge=1, strict=True, exclude_if=lambda value: value is None
    )
    # Initial-run serialization stays compatible with the strict S5 contract.
    continuation: TaskRunContinuation | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    agent_continuation: TaskAgentContinuation | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def one_continuation(self) -> Self:
        if self.continuation is not None and self.agent_continuation is not None:
            raise ValueError("A Task may carry only one native continuation")
        return self

    @property
    def run_generation(self) -> int:
        carried = self.continuation or self.agent_continuation
        return carried.run_generation if carried is not None else 1

    @property
    def parent_run_id(self) -> str | None:
        carried = self.continuation or self.agent_continuation
        return carried.parent_run_id if carried is not None else None


class PrepareTaskActivityResult(ContractModel):
    task_id: UUID
    input_digest: str = Field(pattern="^[0-9a-f]{64}$")
    employee_release_checksum: str = Field(pattern="^[0-9a-f]{64}$")
    input_count: int = Field(ge=1)
    review_context_required: bool = False
    approval_required: bool = False
    risk_level: TaskRiskLevel = "low"
    approver_principal_id: UUID | None = None
    escalation_principal_id: UUID | None = None
    requester_principal_id: UUID | None = None
    agent: TaskAgentBootstrap | None = Field(default=None, exclude_if=lambda value: value is None)


class InspectTaskArtifactResult(ContractModel):
    task_id: UUID
    source_artifact_id: UUID
    source_artifact_version: int = Field(ge=1)
    output_artifact_id: UUID
    output_artifact_version: int = Field(ge=1)
    evidence_id: UUID
    source_checksum: str = Field(pattern="^[0-9a-f]{64}$")
    output_checksum: str = Field(pattern="^[0-9a-f]{64}$")
    byte_count: int = Field(ge=1)
    content_summary: dict[str, Any]
    operation_id: UUID


class StageTaskArtifactResult(ContractModel):
    task_id: UUID
    source_checksum: str = Field(pattern="^[0-9a-f]{64}$")
    output_checksum: str = Field(pattern="^[0-9a-f]{64}$")
    output_size_bytes: int = Field(ge=1, le=10485760)
    byte_count: int = Field(ge=1)
    content_summary: dict[str, Any]


class CommitApprovedTaskInput(ContractModel):
    request: TaskWorkflowInput
    stage: StageTaskArtifactResult
    approval: ApprovalWorkflowOutcome


class RecordTaskResultInput(ContractModel):
    request: TaskWorkflowInput
    result: InspectTaskArtifactResult


class CompensateTaskResult(ContractModel):
    task_id: UUID
    original_operation_id: UUID
    compensation_operation_id: UUID
    outcome: Literal["abandoned", "no_delivery", "manual_handled"]
    output_artifact_id: UUID | None
    evidence_id: UUID | None
    publication_resolution: TaskPublicationResolutionReference | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def explicit_manual_handling(self) -> Self:
        if (self.outcome == "manual_handled") != (self.publication_resolution is not None):
            raise ValueError("Manual handling requires its actual independent disposition proof")
        return self


class MarkTaskCompensationPendingInput(ContractModel):
    request: TaskWorkflowInput
    failure_code: Literal["compensation_activity_failed"]


class TaskWorkflowResult(ContractModel):
    tenant_id: UUID
    task_id: UUID
    workflow_id: str
    run_id: str
    source_checksum: str = Field(pattern="^[0-9a-f]{64}$")
    output_artifact_id: UUID
    output_artifact_version: int = Field(ge=1)
    output_checksum: str = Field(pattern="^[0-9a-f]{64}$")
    evidence_id: UUID
    byte_count: int = Field(ge=1)
    content_summary: dict[str, Any]
