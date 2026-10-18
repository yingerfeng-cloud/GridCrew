"""Protected proof of the actual ordered Agent cleanup, separate from external reversal."""

from typing import Literal, Self
from uuid import UUID, uuid5

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import FrozenContract
from gridcrew_contracts.execution import CompensateTaskResult, TaskWorkflowInput

AGENT_COMPENSATION_KIND = "task_agent_compensation_v1"
AGENT_COMPENSATION_SOURCE = "gridcrew.task.agent-compensation.v1"


class TaskAgentCompensationEvidence(FrozenContract):
    profile: Literal["gridcrew.task.agent-compensation.v1"] = "gridcrew.task.agent-compensation.v1"
    task_request: TaskWorkflowInput
    completion: CompensateTaskResult
    namespace: str = Field(min_length=1, max_length=128)
    workflow_id: str = Field(min_length=1, max_length=256)
    run_id: str = Field(min_length=1, max_length=64)
    actor_principal_id: UUID
    recorded_at: AwareDatetime

    @property
    def evidence_id(self) -> UUID:
        return uuid5(self.completion.compensation_operation_id, "agent-compensation-evidence")

    @model_validator(mode="after")
    def original_ordered_cleanup(self) -> Self:
        if (
            self.task_request.projection_sequence is None
            or self.completion.task_id != self.task_request.task_id
        ):
            raise ValueError("Agent cleanup proof needs its actual ordered Task request and result")
        return self
