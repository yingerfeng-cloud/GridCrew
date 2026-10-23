"""Private original plan-read return, separate from a live execution permit."""

import json
from typing import Literal, Self
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import FrozenContract
from gridcrew_contracts.model_execution import ModelExecutionBinding, NativeReference
from gridcrew_contracts.task_agent import TaskAgentDecisionRequest, TaskAgentPlan

PLAN_READ_OPERATION = "task_agent_plan_read"


def plan_read_operation_id(
    tenant: UUID, task: UUID, binding: ModelExecutionBinding, activity_id: str
) -> UUID:
    value = json.dumps(
        [
            str(tenant),
            str(task),
            binding.namespace,
            binding.workflow_id,
            binding.run_id,
            activity_id,
        ],
        separators=(",", ":"),
    )
    return uuid5(NAMESPACE_URL, "gridcrew/task/agent-plan-read/v1/" + value)


class TaskAgentPlanRead(FrozenContract):
    profile: Literal["gridcrew.task.agent.plan-read.v1"] = "gridcrew.task.agent.plan-read.v1"
    operation_id: UUID
    binding: ModelExecutionBinding
    activity_id: NativeReference
    observed_at: AwareDatetime
    request: TaskAgentDecisionRequest = Field(repr=False)
    result: TaskAgentPlan = Field(repr=False)

    @model_validator(mode="after")
    def original_binding(self) -> Self:
        c = self.request.inputs.context
        if (
            self.operation_id
            != plan_read_operation_id(
                self.request.tenant_id, self.request.task_id, self.binding, self.activity_id
            )
            or c.scope.organization_id is None
            or c.scope.workspace_id is None
            or c.run_generation != self.binding.run_generation
            or self.result.decision != self.request.cognition.decision
        ):
            raise ValueError("Original plan read requires one fixed Task and native request")
        return self
