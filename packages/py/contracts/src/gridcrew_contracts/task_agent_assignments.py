"""Explicit independent humans; assignment and eligibility checks grant no approval."""

from typing import Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract, non_nil_uuid


class TaskAgentHumanAssignment(FrozenContract):
    approver_principal_id: UUID
    escalation_principal_id: UUID | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def independent_humans(self) -> Self:
        non_nil_uuid(self.approver_principal_id, "approver_principal_id")
        if self.escalation_principal_id is not None:
            non_nil_uuid(self.escalation_principal_id, "escalation_principal_id")
            if self.approver_principal_id == self.escalation_principal_id:
                raise ValueError("Escalation requires a distinct independent human")
        return self


class CheckEvaluationHumanAssignment(FrozenContract):
    candidate_checksum: Checksum
    human_approval: TaskAgentHumanAssignment


class CheckedEvaluationHumanAssignment(FrozenContract):
    tenant_id: UUID
    release_id: UUID
    candidate_checksum: Checksum
    evaluation_context_id: UUID
    execution_principal_id: UUID
    workspace_id: UUID
    human_approval: TaskAgentHumanAssignment
    checked_at: AwareDatetime
    status: Literal["eligible_at_check"] = "eligible_at_check"
