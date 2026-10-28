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
        self.approval_deadline_calls = 0
        self.restart_second_window = False

    @workflow.run
    async def run(self, request: TaskWorkflowInput) -> TaskWorkflowResult:
        # Initial model admission needs a complete send/archive window. The
        # late policy crosses its legal 75s model deadline without changing
        # production deadlines or fabricating a future resumed_at timestamp.
        self.window_seconds = 80 if request.correlation_id == "late-escalation" else 2
        self.restart_second_window = request.correlation_id == "restart-escalation"
        return await super().run(request)

    def _agent_approval_deadline(self) -> datetime:
        self.approval_deadline_calls += 1
        if self.restart_second_window and self.approval_deadline_calls > 1:
            # Restart tests availability of the original automatic credit. Keep
            # first-round timeout real, then use the existing production policy.
            # Expiry counterexamples continue to use the short second window.
            return super()._agent_approval_deadline()
        return workflow.now() + timedelta(seconds=self.window_seconds)
