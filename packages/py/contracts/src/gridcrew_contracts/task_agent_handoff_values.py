"""A fixed human replan request; its context never grants execution permission."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from gridcrew_contracts.agent_evidence import AgentDecisionEvidenceReference
from gridcrew_contracts.assembly import (
    AssetScopeContract,
    AssetVersionContract,
    Checksum,
    FrozenContract,
    non_nil_uuid,
)


class TaskAgentHandoffInputValues(FrozenContract):
    # Keep the existing public review_context submission shape. The server descriptor
    # identifies a handoff, and the accepted digest uses its distinct profile version.
    review_context: Annotated[str, Field(min_length=1, max_length=512, repr=False)]

    @field_validator("review_context")
    @classmethod
    def bounded_context(cls, value: str) -> str:
        if not value.strip() or "\x00" in value:
            raise ValueError("Handoff context must be bounded nonblank human input")
        return value.strip()


class TaskAgentHandoffInputSchema(FrozenContract):
    profile: Literal["gridcrew.task.agent.handoff-input.v1"] = (
        "gridcrew.task.agent.handoff-input.v1"
    )
    action: Literal["replan"] = "replan"
    scope: AssetScopeContract
    task_id: UUID
    release: AssetVersionContract
    baseline_input_digest: Checksum
    input_revision: Annotated[int, Field(strict=True, ge=1, le=6)]
    preparation_operation_id: UUID
    opening_checksum: Checksum
    source_decision: AgentDecisionEvidenceReference
    plan_checksum: Checksum

    @model_validator(mode="after")
    def exact_task(self) -> Self:
        non_nil_uuid(self.task_id, "task_id")
        non_nil_uuid(self.preparation_operation_id, "preparation_operation_id")
        identity = self.source_decision.identity
        if (
            self.scope.organization_id is None
            or self.scope.workspace_id is None
            or self.release.kind != "employee_release"
            or self.release.scope.tenant_id != self.scope.tenant_id
            or self.release.scope.organization_id not in {None, self.scope.organization_id}
            or self.release.scope.workspace_id not in {None, self.scope.workspace_id}
            or self.source_decision.result != "checked_candidate"
            or (identity.release_checksum, identity.input_digest, identity.input_revision)
            != (self.release.checksum, self.baseline_input_digest, self.input_revision)
        ):
            raise ValueError("Handoff must preserve its exact checked Task decision")
        return self
