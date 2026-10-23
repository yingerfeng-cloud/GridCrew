"""Native checkpoint lookup and restored preparation facts; no model or human values."""

import hashlib
from typing import Literal, Self

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import FrozenContract
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.execution import TaskWorkflowInput
from gridcrew_contracts.task_agent import TaskAgentBootstrap
from gridcrew_contracts.task_agent_preparation_snapshot import TaskAgentPreparationSnapshot


class TaskAgentCheckpointRequest(FrozenContract):
    request: TaskWorkflowInput
    bootstrap: TaskAgentBootstrap

    @model_validator(mode="after")
    def fixed_owner(self) -> Self:
        c = self.bootstrap.inputs.context
        if (
            self.request.continuation is not None
            or (self.request.tenant_id, self.request.task_id, self.request.run_generation)
            != (c.scope.tenant_id, c.owner_id, c.run_generation)
            or not 2 <= c.input_revision <= 7
            or c.logical_step != f"input-plan-{c.input_revision}"
            or self.bootstrap.inputs.operation != "plan"
        ):
            raise ValueError("Agent checkpoint must describe its prepared current input")
        return self


def task_agent_checkpoint_checksum(request: TaskAgentCheckpointRequest) -> str:
    return hashlib.sha256(assembly_bytes(request.model_dump(mode="json"))).hexdigest()


def task_agent_restore_checksum(request: TaskWorkflowInput) -> str:
    return hashlib.sha256(assembly_bytes(request.model_dump(mode="json"))).hexdigest()


class TaskAgentRestoreDocument(FrozenContract):
    profile: Literal["gridcrew.task.agent.restore.v1"] = "gridcrew.task.agent.restore.v1"
    request: TaskWorkflowInput
    bootstrap: TaskAgentBootstrap
    restored_at: AwareDatetime
    native_snapshot: TaskAgentPreparationSnapshot | None = Field(
        default=None, exclude_if=lambda value: value is None, repr=False
    )

    @model_validator(mode="after")
    def fixed_restoration(self) -> Self:
        if self.native_snapshot is not None and (
            self.native_snapshot.request != self.request
            or self.native_snapshot.result.agent != self.bootstrap
        ):
            raise ValueError("Restored preparation snapshot differs from its original request")
        ref, c = self.request.agent_continuation, self.bootstrap.inputs.context
        if (
            ref is None
            or (
                self.request.tenant_id,
                self.request.task_id,
                ref.run_generation,
                ref.input_revision,
                ref.input_digest,
                ref.deadline,
            )
            != (
                c.scope.tenant_id,
                c.owner_id,
                c.run_generation,
                c.input_revision,
                c.input_digest,
                self.bootstrap.inputs.deadline,
            )
            or self.bootstrap.preparation_operation_id is None
            or self.restored_at >= self.bootstrap.inputs.deadline
            or c.logical_step != f"input-plan-{c.input_revision}"
        ):
            raise ValueError("Restoration must retain its original inputs and automatic deadline")
        return self
