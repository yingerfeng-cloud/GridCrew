"""Immutable M3 Task inputs and preparation facts; no permission or funding assertions."""

from datetime import timedelta
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract, PayloadReference, non_nil_uuid
from gridcrew_contracts.model_execution import NativeReference
from gridcrew_contracts.task_agent import TaskAgentBootstrap
from gridcrew_contracts.task_agent_preparation_snapshot import TaskAgentPreparationSnapshot


class TaskAgentInputManifest(FrozenContract):
    schema_version: Literal[2] = 2
    purpose: Literal["formal", "evaluation", "sandbox"]
    employee_id: UUID
    execution_principal_id: UUID
    evaluation_context_id: UUID | None = None
    goal_input: PayloadReference
    sources: tuple[PayloadReference, ...] = Field(default=(), max_length=31)
    require_approval: Annotated[bool, Field(strict=True)] = False
    approver_principal_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    escalation_principal_id: UUID | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def exact_references(self) -> Self:
        non_nil_uuid(self.employee_id, "employee_id")
        non_nil_uuid(self.execution_principal_id, "execution_principal_id")
        for name in ("approver_principal_id", "escalation_principal_id"):
            value = getattr(self, name)
            if value is not None:
                non_nil_uuid(value, name)
                if value == self.execution_principal_id:
                    raise ValueError("Approval assignment requires an independent human identity")
        if self.escalation_principal_id is not None and (
            self.approver_principal_id is None
            or self.escalation_principal_id == self.approver_principal_id
        ):
            raise ValueError("Escalation requires a distinct primary approval assignment")
        if self.evaluation_context_id is not None:
            non_nil_uuid(self.evaluation_context_id, "evaluation_context_id")
        if (self.purpose == "formal") != (self.evaluation_context_id is None):
            raise ValueError("M3 Task purpose requires its exact isolated or formal context")
        refs = (self.goal_input, *self.sources)
        if len({(r.artifact_id, r.artifact_version) for r in refs}) != len(refs):
            raise ValueError("M3 Task inputs must be unique fixed Artifact versions")
        return self


class TaskAgentPreparationDocument(FrozenContract):
    profile: Literal["gridcrew.task.agent.preparation.v1"] = "gridcrew.task.agent.preparation.v1"
    tenant_id: UUID
    task_id: UUID
    namespace: NativeReference
    workflow_id: NativeReference
    first_run_id: NativeReference
    workflow_build_id: NativeReference
    prepared_at: AwareDatetime
    bootstrap: TaskAgentBootstrap
    native_snapshot: TaskAgentPreparationSnapshot | None = Field(
        default=None, exclude_if=lambda value: value is None, repr=False
    )

    @model_validator(mode="after")
    def fixed_initial_step(self) -> Self:
        non_nil_uuid(self.tenant_id, "tenant_id")
        non_nil_uuid(self.task_id, "task_id")
        inputs = self.bootstrap.inputs
        c = inputs.context
        if self.native_snapshot is not None and (
            self.native_snapshot.result.agent != self.bootstrap
            or self.native_snapshot.request.continuation is not None
            or self.native_snapshot.request.agent_continuation is not None
            or self.native_snapshot.request.run_generation != 1
        ):
            raise ValueError("Initial preparation snapshot differs from its original bootstrap")
        if (
            (c.scope.tenant_id, c.owner_id) != (self.tenant_id, self.task_id)
            or c.owner_type != "task"
            or c.input_revision != 1
            or c.logical_step != "initial-plan"
            or inputs.operation != "plan"
            or inputs.deadline
            != self.prepared_at + timedelta(seconds=self.bootstrap.max_automatic_seconds)
        ):
            raise ValueError("Preparation must bind its original bounded Task cognition inputs")
        return self

    @property
    def input_digest(self) -> Checksum:
        return self.bootstrap.inputs.context.input_digest
