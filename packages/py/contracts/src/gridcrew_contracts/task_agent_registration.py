"""Private original result-registration fact, saved with its existing Task projection."""

from typing import Annotated, Literal, Self
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import AssetScopeContract, FrozenContract
from gridcrew_contracts.execution import PrepareTaskActivityResult, RecordTaskResultInput
from gridcrew_contracts.model_execution import NativeReference

REGISTRATION_OPERATION = "task_agent_record_result"


def task_registration_operation_id(tenant_id: UUID, task_id: UUID) -> UUID:
    return uuid5(NAMESPACE_URL, f"gridcrew/task/agent-result-registration/{tenant_id}/{task_id}/v1")


class TaskAgentResultRegistration(FrozenContract):
    profile: Literal["gridcrew.task.agent.result-registration.v1"] = (
        "gridcrew.task.agent.result-registration.v1"
    )
    operation_id: UUID
    scope: AssetScopeContract
    actor_principal_id: UUID
    namespace: NativeReference
    workflow_id: NativeReference
    run_id: NativeReference
    workflow_build_id: NativeReference
    input_revision: Annotated[int, Field(strict=True, ge=1)]
    registered_at: AwareDatetime
    request: RecordTaskResultInput = Field(repr=False)
    result: PrepareTaskActivityResult = Field(repr=False)

    @model_validator(mode="after")
    def one_original_task(self) -> Self:
        request = self.request.request
        if (
            request.tenant_id != self.scope.tenant_id
            or self.scope.organization_id is None
            or self.scope.workspace_id is None
            or request.projection_sequence is None
            or self.operation_id
            != task_registration_operation_id(request.tenant_id, request.task_id)
            or self.request.result.task_id != request.task_id
            or self.result.task_id != request.task_id
        ):
            raise ValueError("Result registration requires one original ordered Task request")
        return self
