"""Native verification port; a PostgreSQL projection never grants model execution."""

from typing import Protocol

from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.model_execution import ModelExecutionBinding
from gridcrew_contracts.task_agent import TaskAgentDecisionRequest


class NativeModelExecutionVerifier(Protocol):
    async def verify(self, binding: ModelExecutionBinding, request: ModelCallRequest) -> None:
        """Check this SDK Activity against the pinned native run, current step and cancellation."""
        ...


class NativeModelInputExecutionVerifier(Protocol):
    async def verify_inputs(
        self, binding: ModelExecutionBinding, inputs: ModelCallInputs
    ) -> None: ...


class NativeTaskAgentPlanVerifier(Protocol):
    async def verify(
        self, binding: ModelExecutionBinding, request: TaskAgentDecisionRequest
    ) -> None:
        """Prove the exact plan-read Activity is still pending in the current Task run."""
        ...
