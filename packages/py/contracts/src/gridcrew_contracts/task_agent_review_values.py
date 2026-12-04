"""Reference-only review input. Human comments stay in the protected command store."""

from datetime import timedelta
from typing import Annotated, Literal, Self
from uuid import UUID, uuid5

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import (
    AssetScopeContract,
    AssetVersionContract,
    Checksum,
    FrozenContract,
    non_nil_uuid,
)
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.model_execution import ModelExecutionBinding, NativeReference


class TaskAgentReviewOrigin(FrozenContract):
    approval_id: UUID
    approval_round: Annotated[int, Field(strict=True, ge=1, le=6)]
    subject_digest: Checksum
    preparation_operation_id: UUID
    preparation_checksum: Checksum
    plan_checksum: Checksum
    parent: ModelExecutionBinding
    child_workflow_id: NativeReference
    child_run_id: NativeReference
    outcome_checksum: Checksum
    command_id: UUID
    reason_checksum: Checksum
    original_deadline: AwareDatetime
    paused_at: AwareDatetime
    resumed_at: AwareDatetime
    remaining_microseconds: Annotated[int, Field(strict=True, ge=1, le=300_000_000)]
    deadline: AwareDatetime

    @model_validator(mode="after")
    def exact_credit(self) -> Self:
        for identity in (self.approval_id, self.preparation_operation_id, self.command_id):
            non_nil_uuid(identity, "review_origin_identity")
        if (
            self.resumed_at < self.paused_at
            or self.remaining_microseconds
            != (self.original_deadline - self.paused_at) // timedelta(microseconds=1)
            or self.deadline
            != self.resumed_at + timedelta(microseconds=self.remaining_microseconds)
            or len(assembly_bytes(self.model_dump(mode="json"))) > 4096
        ):
            raise ValueError("Review input must preserve the original automatic time credit")
        return self


class TaskAgentReviewInputSchema(FrozenContract):
    profile: Literal["gridcrew.task.agent.review-input.v1"] = "gridcrew.task.agent.review-input.v1"
    scope: AssetScopeContract
    task_id: UUID
    release: AssetVersionContract
    baseline_input_digest: Checksum
    input_revision: Annotated[int, Field(strict=True, ge=1, le=6)]
    origin: TaskAgentReviewOrigin

    @model_validator(mode="after")
    def exact_scope(self) -> Self:
        non_nil_uuid(self.task_id, "task_id")
        if self.release.kind != "employee_release" or (
            self.release.scope.tenant_id != self.scope.tenant_id
            or self.release.scope.organization_id not in {None, self.scope.organization_id}
            or self.release.scope.workspace_id not in {None, self.scope.workspace_id}
        ):
            raise ValueError("Review input must preserve its fixed scoped Release")
        return self

    @property
    def request_id(self) -> UUID:
        return uuid5(
            self.origin.command_id, f"agent-review-input:{self.task_id}:{self.input_revision}"
        )

    @property
    def revision_id(self) -> UUID:
        return uuid5(self.request_id, "revision:1")


class TaskAgentReviewInputValues(FrozenContract):
    schema_version: Literal[3] = 3
    source_command_id: UUID
    reason_checksum: Checksum

    @model_validator(mode="after")
    def actual_command(self) -> Self:
        non_nil_uuid(self.source_command_id, "source_command_id")
        return self
