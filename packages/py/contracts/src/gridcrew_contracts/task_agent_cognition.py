"""Private original cognitive return, bound to one actual native Activity attempt."""

import json
from typing import Annotated, Literal, Self
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract
from gridcrew_contracts.cognition import CognitiveStepResult
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.model_execution import ModelExecutionBinding, NativeReference

COGNITION_OPERATION = "task_agent_cognition"
type CognitiveAttempt = Annotated[int, Field(strict=True, ge=1, le=2)]


def cognition_operation_id(
    tenant: UUID,
    task: UUID,
    binding: ModelExecutionBinding,
    activity_id: str,
    activity_attempt: int,
) -> UUID:
    value = json.dumps(
        [
            str(tenant),
            str(task),
            binding.namespace,
            binding.workflow_id,
            binding.run_id,
            activity_id,
            activity_attempt,
        ],
        separators=(",", ":"),
    )
    return uuid5(NAMESPACE_URL, "gridcrew/task/agent-cognition/v1/" + value)


class TaskAgentNativeAttempt(FrozenContract):
    """Server-observed cognitive attempt, without task token or execution permission."""

    binding: ModelExecutionBinding
    activity_id: NativeReference
    attempt: CognitiveAttempt
    request_checksum: Checksum


class TaskAgentCognition(FrozenContract):
    profile: Literal["gridcrew.task.agent.cognition.v1"] = "gridcrew.task.agent.cognition.v1"
    operation_id: UUID
    binding: ModelExecutionBinding
    activity_id: NativeReference
    activity_attempt: CognitiveAttempt
    observed_at: AwareDatetime
    request: ModelCallInputs | ModelCallRequest = Field(repr=False)
    funded_request: ModelCallRequest = Field(repr=False)
    result: CognitiveStepResult = Field(repr=False)

    @model_validator(mode="after")
    def original_binding(self) -> Self:
        c = self.request.context
        semantic = ModelCallInputs.model_validate(
            self.funded_request.model_dump(
                exclude={"call_key", "request_hash", "budget_reservation_id"}
            )
        )
        if (
            self.operation_id
            != cognition_operation_id(
                c.scope.tenant_id,
                c.owner_id,
                self.binding,
                self.activity_id,
                self.activity_attempt,
            )
            or c.owner_type != "task"
            or c.scope.organization_id is None
            or c.scope.workspace_id is None
            or c.run_generation != self.binding.run_generation
            or (
                self.request != self.funded_request
                if isinstance(self.request, ModelCallRequest)
                else self.request != semantic
            )
            or self.result.invocation.request_hash != self.funded_request.request_hash
        ):
            raise ValueError(
                "Original cognition requires its exact Task request and native attempt"
            )
        return self
