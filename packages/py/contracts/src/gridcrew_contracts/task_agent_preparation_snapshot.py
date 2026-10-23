"""Private original preparation payloads, not permission or a privacy certificate."""

from typing import Literal, Self

from pydantic import Field, model_validator

from gridcrew_contracts.assembly import FrozenContract
from gridcrew_contracts.execution import PrepareTaskActivityResult, TaskWorkflowInput


class TaskAgentPreparationSnapshot(FrozenContract):
    profile: Literal["gridcrew.task.agent.native-preparation.v1"] = (
        "gridcrew.task.agent.native-preparation.v1"
    )
    request: TaskWorkflowInput = Field(repr=False)
    result: PrepareTaskActivityResult = Field(repr=False)

    @model_validator(mode="after")
    def original_owner(self) -> Self:
        bootstrap = self.result.agent
        if bootstrap is None or (
            self.request.tenant_id,
            self.request.task_id,
            self.request.run_generation,
            self.result.task_id,
            self.result.input_digest,
            self.result.employee_release_checksum,
        ) != (
            bootstrap.inputs.context.scope.tenant_id,
            bootstrap.inputs.context.owner_id,
            bootstrap.inputs.context.run_generation,
            bootstrap.inputs.context.owner_id,
            bootstrap.inputs.context.input_digest,
            bootstrap.inputs.context.release.checksum,
        ):
            raise ValueError("Native preparation snapshot requires its exact original owner")
        if (
            self.result.input_count != len(bootstrap.inputs.input_references)
            or self.result.approval_required != bootstrap.require_approval
        ):
            raise ValueError("Native preparation wrapper differs from its original bootstrap")
        return self
