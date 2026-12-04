"""Private receipt of one actual control return; never an external-effect authority."""

import json
from typing import Literal, Self
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import AssetScopeContract, Checksum, FrozenContract
from gridcrew_contracts.execution import (
    CompensateTaskResult,
    MarkTaskCompensationPendingInput,
    TaskWorkflowInput,
)
from gridcrew_contracts.model_execution import NativeReference

CONTROL_COMPLETION_OPERATION = "task_agent_control_completion"
type ControlKind = Literal["compensate", "pending"]
type ControlRequest = TaskWorkflowInput | MarkTaskCompensationPendingInput
type DeliveryState = Literal[
    "claimed",
    "applied",
    "outcome_unknown",
    "failed",
    "compensating",
    "compensated",
    "compensation_pending",
]


def control_completion_id(
    kind: ControlKind, request: TaskWorkflowInput, namespace: str, workflow_id: str, run_id: str
) -> UUID:
    key = json.dumps(
        [
            str(request.tenant_id),
            str(request.task_id),
            kind,
            namespace,
            workflow_id,
            run_id,
            request.projection_sequence,
        ],
        separators=(",", ":"),
    )
    return uuid5(NAMESPACE_URL, "gridcrew/task/agent-control-completion/v1/" + key)


class TaskAgentControlCompletion(FrozenContract):
    profile: Literal["gridcrew.task.agent.control-completion.v1"] = (
        "gridcrew.task.agent.control-completion.v1"
    )
    kind: ControlKind
    operation_id: UUID
    scope: AssetScopeContract
    actor_principal_id: UUID
    namespace: NativeReference
    workflow_id: NativeReference
    run_id: NativeReference
    workflow_build_id: NativeReference
    activity_id: NativeReference | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    release_checksum: Checksum
    observed_at: AwareDatetime
    delivery_state: DeliveryState
    request: ControlRequest = Field(repr=False)
    result: CompensateTaskResult | None = Field(repr=False)

    @property
    def task_request(self) -> TaskWorkflowInput:
        return self.request if isinstance(self.request, TaskWorkflowInput) else self.request.request

    @model_validator(mode="after")
    def one_ordered_control(self) -> Self:
        request = self.task_request
        if (
            request.projection_sequence is None
            or request.tenant_id != self.scope.tenant_id
            or self.scope.organization_id is None
            or self.scope.workspace_id is None
            or self.operation_id
            != control_completion_id(
                self.kind, request, self.namespace, self.workflow_id, self.run_id
            )
            or (self.kind == "compensate") != isinstance(self.request, TaskWorkflowInput)
            or (self.kind == "compensate") != (self.result is not None)
            or (self.result is not None and self.result.task_id != request.task_id)
        ):
            raise ValueError(
                "Control completion requires one original ordered Task request and return"
            )
        return self
