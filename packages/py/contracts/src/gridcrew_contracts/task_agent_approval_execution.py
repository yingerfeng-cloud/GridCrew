"""Reference-only approval continuation; it never alters the original model request."""

import hashlib
from datetime import timedelta
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract, non_nil_uuid
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.model_execution import NativeReference
from gridcrew_contracts.task_agent_escalation_origin import TaskAgentEscalationOrigin


class TaskAgentApprovalExecution(FrozenContract):
    profile: Literal["gridcrew.task.agent.approval-execution.v1"] = (
        "gridcrew.task.agent.approval-execution.v1"
    )
    approval_id: UUID
    round: Annotated[int, Field(strict=True, ge=1, le=6)]
    subject_digest: Checksum
    preparation_operation_id: UUID
    preparation_checksum: Checksum
    plan_checksum: Checksum
    child_workflow_id: NativeReference
    child_run_id: NativeReference
    outcome_checksum: Checksum
    original_deadline: AwareDatetime
    approval_deadline: AwareDatetime
    paused_at: AwareDatetime
    resumed_at: AwareDatetime
    remaining_microseconds: Annotated[int, Field(strict=True, ge=1, le=300_000_000)]
    deadline: AwareDatetime
    max_output_bytes: Annotated[int, Field(strict=True, ge=1, le=10485760)] | None = None
    require_source_checksum: Checksum | None = None
    escalation_origin: TaskAgentEscalationOrigin | None = Field(
        default=None, exclude_if=lambda v: v is None
    )

    @model_validator(mode="after")
    def exact_remaining_credit(self) -> Self:
        non_nil_uuid(self.approval_id, "approval_id")
        non_nil_uuid(self.preparation_operation_id, "preparation_operation_id")
        if (
            self.resumed_at < self.paused_at
            or self.resumed_at >= self.approval_deadline
            or self.remaining_microseconds
            != (self.original_deadline - self.paused_at) // timedelta(microseconds=1)
            or self.deadline
            != min(
                self.resumed_at + timedelta(microseconds=self.remaining_microseconds),
                self.approval_deadline,
            )
            or len(assembly_bytes(self.model_dump(mode="json"))) > 4096
        ):
            raise ValueError(
                "Approval continuation must preserve its exact remaining automatic credit"
            )
        if self.escalation_origin is not None and (
            self.round != 2
            or self.original_deadline != self.escalation_origin.original_deadline
            or self.paused_at != self.escalation_origin.paused_at
            or self.resumed_at < self.escalation_origin.selected_at
        ):
            raise ValueError("Escalated execution must preserve its original approval wait")
        return self


def task_agent_approval_execution_checksum(value: TaskAgentApprovalExecution) -> str:
    return hashlib.sha256(assembly_bytes(value.model_dump(mode="json"))).hexdigest()


class TaskAgentApprovalExecutionAdmission(FrozenContract):
    reference_checksum: Checksum
    workflow_build_id: NativeReference
    run_generation: Annotated[int, Field(strict=True, ge=1)]
    deadline: AwareDatetime
    cancel_requested: Annotated[bool, Field(strict=True)]
