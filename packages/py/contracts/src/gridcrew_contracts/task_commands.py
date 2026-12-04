"""Bounded M2 S3 human input, approval, and command boundary contracts."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import Field, model_validator

from gridcrew_contracts.base import ContractModel
from gridcrew_contracts.task_agent_input_values import TaskAgentInputValues
from gridcrew_contracts.task_agent_review_values import TaskAgentReviewInputValues
from gridcrew_contracts.task_publication_recovery import TaskPublicationResolutionSelection

CommandPhase = Literal[
    "persisted", "delivery_unknown", "accepted", "processing", "completed", "rejected"
]
ApprovalDecisionKind = Literal[
    "approved", "rejected", "changes_requested", "conditionally_approved"
]


class ReviewContextValues(ContractModel):
    review_context: str = Field(min_length=1, max_length=512)


class SubmitInputRevisionRequest(ContractModel):
    command_id: UUID
    values: ReviewContextValues | TaskAgentInputValues
    reason: str = Field(min_length=1, max_length=512)


class RequestTaskCancelRequest(ContractModel):
    command_id: UUID
    expected_projection_version: int = Field(ge=1, strict=True)
    reason: str = Field(min_length=1, max_length=512)


class TaskRecoveryCommandRequest(ContractModel):
    command_id: UUID
    action: Literal["resume_compensation"]
    expected_projection_version: int = Field(ge=1, strict=True)
    reason: str = Field(min_length=1, max_length=512)
    publication_resolution: TaskPublicationResolutionSelection | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class ApprovalConditions(ContractModel):
    require_source_checksum: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")
    max_output_bytes: int | None = Field(default=None, ge=1, le=10485760)

    @model_validator(mode="after")
    def require_a_verifiable_condition(self) -> ApprovalConditions:
        if self.require_source_checksum is None and self.max_output_bytes is None:
            raise ValueError("conditional approval requires a verifiable condition")
        return self


class SubmitApprovalDecisionRequest(ContractModel):
    command_id: UUID
    decision: ApprovalDecisionKind
    conditions: ApprovalConditions | None = None
    expected_subject_digest: str | None = Field(
        default=None, pattern="^[0-9a-f]{64}$", exclude_if=lambda value: value is None
    )
    reason: str = Field(min_length=1, max_length=512)

    @model_validator(mode="after")
    def condition_shape_matches_decision(self) -> SubmitApprovalDecisionRequest:
        if (self.decision == "conditionally_approved") != (self.conditions is not None):
            raise ValueError("conditions are only valid for conditional approval")
        return self


class CommandReceiptView(ContractModel):
    tenant_id: UUID
    task_id: UUID
    command_id: UUID
    command_type: Literal["provide_input", "approval_decide", "cancel", "resume_compensation"]
    target_input_round: int | None
    target_approval_round: int | None
    phase: CommandPhase
    result_code: str | None
    result_summary: dict[str, Any]
    run_id: str | None
    run_generation: int = Field(ge=1)
    accepted_at: datetime | None
    completed_at: datetime | None
    receipt_sequence: int = Field(ge=1)


class InputRevisionView(ContractModel):
    id: UUID
    request_id: UUID
    round: int = Field(ge=1)
    revision: int = Field(ge=1)
    submitted_by: UUID
    values: ReviewContextValues | TaskAgentInputValues | TaskAgentReviewInputValues
    input_digest: str = Field(pattern="^[0-9a-f]{64}$")
    created_at: datetime


class InputRequestView(ContractModel):
    id: UUID
    task_id: UUID
    round: int = Field(ge=1)
    request_schema: dict[str, Any] = Field(alias="schema")
    assignee_principal_id: UUID
    deadline_at: datetime
    close_reason: Literal["provided", "timed_out", "cancelled"] | None
    closed_at: datetime | None
    revisions: list[InputRevisionView]


class InputRequestList(ContractModel):
    items: list[InputRequestView]


class ApprovalRoundView(ContractModel):
    round: int = Field(ge=1)
    target_action: str
    subject_digest: str = Field(pattern="^[0-9a-f]{64}$")
    risk_level: Literal["low", "medium", "high", "critical"]
    approver_principal_id: UUID
    escalation_principal_id: UUID | None
    deadline_at: datetime
    status_view: str
    decision: (
        Literal["approved", "rejected", "changes_requested", "conditionally_approved", "timed_out"]
        | None
    )


class ApprovalView(ContractModel):
    id: UUID
    task_id: UUID
    approval_type: str
    rounds: list[ApprovalRoundView]


class ApprovalList(ContractModel):
    items: list[ApprovalView]


class InputCommandMessage(ContractModel):
    schema_version: Literal[1] = 1
    tenant_id: UUID
    task_id: UUID
    command_id: UUID
    round: int = Field(ge=1)


class TaskLifecycleCommandMessage(ContractModel):
    schema_version: Literal[1] = 1
    tenant_id: UUID
    task_id: UUID
    command_id: UUID
    command_type: Literal["cancel", "resume_compensation"]


class AuthorizeTaskLifecycleCommandInput(ContractModel):
    message: TaskLifecycleCommandMessage
    compensation_pending: bool = False


class CompleteTaskRecoveryCommandInput(ContractModel):
    message: TaskLifecycleCommandMessage
    outcome: Literal["compensated", "pending", "manual_handled"]


class OpenInputRequestInput(ContractModel):
    schema_version: Literal[1] = 1
    tenant_id: UUID
    task_id: UUID
    round: int = Field(ge=1)
    baseline_input_digest: str = Field(pattern="^[0-9a-f]{64}$")
    assignee_principal_id: UUID
    deadline_at: datetime
    correlation_id: str
    trace_id: str


class InputRevisionOutcome(ContractModel):
    request_id: UUID
    revision_id: UUID
    round: int = Field(ge=1)
    revision: int = Field(ge=1)
    input_digest: str = Field(pattern="^[0-9a-f]{64}$")
    submitted_by: UUID


class ApprovalCommandMessage(ContractModel):
    schema_version: Literal[1] = 1
    tenant_id: UUID
    task_id: UUID
    approval_id: UUID
    command_id: UUID
    round: int = Field(ge=1)


class ApprovalWorkflowInput(ContractModel):
    schema_version: Literal[1] = 1
    tenant_id: UUID
    task_id: UUID
    approval_id: UUID
    round: int = Field(ge=1)
    subject_digest: str = Field(pattern="^[0-9a-f]{64}$")
    input_digest: str = Field(pattern="^[0-9a-f]{64}$")
    input_revision_id: UUID | None = None
    source_checksum: str = Field(pattern="^[0-9a-f]{64}$")
    output_checksum: str = Field(pattern="^[0-9a-f]{64}$")
    output_size_bytes: int = Field(ge=1, le=10485760)
    target_action: Literal["task:deliver_result"]
    risk_level: Literal["low", "medium", "high", "critical"]
    approver_principal_id: UUID
    escalation_principal_id: UUID | None
    deadline_at: datetime
    correlation_id: str
    trace_id: str


class ApprovalWorkflowOutcome(ContractModel):
    approval_id: UUID
    round: int = Field(ge=1)
    subject_digest: str = Field(pattern="^[0-9a-f]{64}$")
    decision: Literal[
        "approved", "rejected", "changes_requested", "conditionally_approved", "timed_out"
    ]
    command_id: UUID
    decided_by: UUID
    conditions: ApprovalConditions | None
    decided_at: datetime


class CommandProcessingResult(ContractModel):
    command_id: UUID
    phase: Literal["accepted", "completed", "rejected"]
    result_code: str
    result_summary: dict[str, Any]
    approval_outcome: ApprovalWorkflowOutcome | None = None
    input_revision: InputRevisionOutcome | None = None


def approval_subject_digest(
    *,
    tenant_id: UUID,
    task_id: UUID,
    round: int,
    input_digest: str,
    input_revision_id: UUID | None,
    source_checksum: str,
    output_checksum: str,
    output_size_bytes: int,
) -> str:
    """Bind an approval to exact Task/input/output facts, not a UI boolean."""

    value = {
        "schema_version": 1,
        "tenant_id": str(tenant_id),
        "task_id": str(task_id),
        "round": round,
        "target_action": "task:deliver_result",
        "input_digest": input_digest,
        "input_revision_id": str(input_revision_id) if input_revision_id else None,
        "source_checksum": source_checksum,
        "output_checksum": output_checksum,
        "output_size_bytes": output_size_bytes,
    }
    encoded = json.dumps(value, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(encoded.encode()).hexdigest()
