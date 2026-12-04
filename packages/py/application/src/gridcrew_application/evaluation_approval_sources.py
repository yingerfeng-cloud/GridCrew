"""Read-only approval History port, called only after current scoped approval authorization."""

from typing import Protocol

from gridcrew_contracts.evaluation_approvals import HistoricalNativeApproval
from gridcrew_contracts.evaluation_native import EvaluationNativeRun
from gridcrew_contracts.task_agent import TaskAgentStepRequest
from gridcrew_contracts.task_agent_approval_round import TaskAgentApprovalWorkflowInput


class HistoricalApprovalNativeReader(Protocol):
    @property
    def verifier_checksum(self) -> str: ...

    async def read_approval(
        self,
        parent: EvaluationNativeRun,
        request: TaskAgentStepRequest,
        frame: TaskAgentApprovalWorkflowInput,
    ) -> HistoricalNativeApproval: ...
