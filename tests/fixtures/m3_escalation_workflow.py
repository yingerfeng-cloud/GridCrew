"""Deterministic test policy: shorten human windows while running the real Task kernel."""

from datetime import datetime, timedelta

from gridcrew_contracts import TaskWorkflowInput, TaskWorkflowResult
from gridcrew_temporal_workflows import DigitalEmployeeTaskWorkflow
from gridcrew_temporal_workflows.constants import TASK_WORKFLOW_NAME
from temporalio import workflow


@workflow.defn(name=TASK_WORKFLOW_NAME)
class ShortHumanWindowTask(DigitalEmployeeTaskWorkflow):
    def __init__(self) -> None:
        super().__init__()
        self.window_seconds = 2

    @workflow.run
    async def run(self, request: TaskWorkflowInput) -> TaskWorkflowResult:
        self.window_seconds = 8 if request.correlation_id == "late-escalation" else 2
        return await super().run(request)

    def _agent_approval_deadline(self) -> datetime:
        return workflow.now() + timedelta(seconds=self.window_seconds)
