"""Original Task review admission port; implementations prove actual Temporal facts."""

from typing import Protocol

from gridcrew_contracts.model_execution import ModelExecutionBinding
from gridcrew_contracts.task_agent_review import TaskAgentReviewRequest


class NativeTaskAgentReviewVerifier(Protocol):
    async def verify(
        self, binding: ModelExecutionBinding, request: TaskAgentReviewRequest
    ) -> None: ...
