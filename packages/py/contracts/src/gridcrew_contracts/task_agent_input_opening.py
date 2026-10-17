"""Reference-only request to open human input in the original native Task Run."""

import hashlib
from typing import Annotated, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract, non_nil_uuid
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.model_execution import NativeReference
from gridcrew_contracts.task_agent import TaskAgentDecisionRequest, TaskAgentPlanAdmission
from gridcrew_contracts.task_commands import OpenInputRequestInput


class TaskAgentInputOpenRequest(FrozenContract):
    decision: TaskAgentDecisionRequest
    plan_checksum: Checksum
    input_round: Annotated[int, Field(strict=True, ge=1, le=6)]
    assignee_principal_id: UUID
    deadline_at: AwareDatetime
    correlation_id: NativeReference
    trace_id: NativeReference

    @model_validator(mode="after")
    def fixed_input_round(self) -> Self:
        non_nil_uuid(self.assignee_principal_id, "assignee_principal_id")
        if self.input_round != self.decision.inputs.context.input_revision:
            raise ValueError("Input round must name the exact current cognition revision")
        return self

    def opened_input(self) -> OpenInputRequestInput:
        return OpenInputRequestInput(
            tenant_id=self.decision.tenant_id,
            task_id=self.decision.task_id,
            round=self.input_round,
            baseline_input_digest=self.decision.inputs.context.input_digest,
            assignee_principal_id=self.assignee_principal_id,
            deadline_at=self.deadline_at,
            correlation_id=self.correlation_id,
            trace_id=self.trace_id,
        )


def task_agent_input_open_checksum(request: TaskAgentInputOpenRequest) -> str:
    return hashlib.sha256(assembly_bytes(request.model_dump(mode="json"))).hexdigest()


class TaskAgentInputOpenAdmission(TaskAgentPlanAdmission):
    """Exact currently pending opening Activity, not a permission flag."""
