"""Native evidence required before recording an owned negative approval projection."""

from datetime import datetime
from typing import Protocol

from gridcrew_contracts import TaskWorkflowInput
from gridcrew_contracts.model_execution import ModelExecutionBinding
from gridcrew_contracts.task_agent_approval_round import TaskAgentApprovalWorkflowInput


class NativeApprovalCancellationVerifier(Protocol):
    async def verify_task(
        self, binding: ModelExecutionBinding, request: TaskWorkflowInput
    ) -> None: ...

    async def cancelled_at(
        self, request: TaskAgentApprovalWorkflowInput, child_run_id: str
    ) -> datetime: ...
