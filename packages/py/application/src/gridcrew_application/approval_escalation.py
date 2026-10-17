"""One native-owned escalation of an existing human round, without model execution."""

from typing import Protocol

from gridcrew_contracts.model_execution import ModelExecutionBinding
from gridcrew_contracts.task_agent_escalation import TaskAgentEscalationRequest


class NativeApprovalEscalationVerifier(Protocol):
    async def verify(
        self, binding: ModelExecutionBinding, request: TaskAgentEscalationRequest
    ) -> None: ...
