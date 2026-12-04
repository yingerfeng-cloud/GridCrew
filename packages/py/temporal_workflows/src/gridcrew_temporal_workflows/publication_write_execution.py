"""Actual approved step proof, additionally restricted to the remote Tool queue."""

from gridcrew_contracts.model_execution import ModelExecutionBinding, ModelExecutionProofRejected
from gridcrew_contracts.task_agent import TaskAgentNativeAttempt, TaskAgentStepRequest
from temporalio import activity
from temporalio.client import Client

from gridcrew_temporal_workflows.constants import TASK_TOOL_TASK_QUEUE
from gridcrew_temporal_workflows.task_agent_execution import TemporalTaskAgentStepVerifier


def _remote_write(request: TaskAgentStepRequest) -> activity.Info:
    if (
        not activity.in_activity()
        or request.approval is None
        or request.step.capability.kind != "tool"
    ):
        raise ModelExecutionProofRejected("publication.write.native_context_required")
    info = activity.info()
    if (
        info.is_local
        or info.task_queue != TASK_TOOL_TASK_QUEUE
        or activity.is_cancelled()
        or activity.is_worker_shutdown()
    ):
        raise ModelExecutionProofRejected("publication.write.remote_Tool_queue_required")
    return info


class TemporalTaskPublicationWriteVerifier:
    def __init__(self, client: Client) -> None:
        self.steps = TemporalTaskAgentStepVerifier(client)

    async def verify(self, binding: ModelExecutionBinding, request: TaskAgentStepRequest) -> None:
        before = _remote_write(request)
        await self.steps.verify(binding, request)
        if _remote_write(request) != before:
            raise ModelExecutionProofRejected("publication.write.native_context_changed")

    async def native_attempt(
        self, binding: ModelExecutionBinding, request: TaskAgentStepRequest
    ) -> TaskAgentNativeAttempt:
        before = _remote_write(request)
        observed = await self.steps.native_attempt(binding, request)
        if _remote_write(request) != before:
            raise ModelExecutionProofRejected("publication.write.native_context_changed")
        return observed
