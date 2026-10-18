"""Independent native proof for the exact pending Tool-queue preview Activity."""

import asyncio
from datetime import UTC, datetime, timedelta

from gridcrew_contracts.model_execution import ModelExecutionBinding, ModelExecutionProofRejected
from gridcrew_contracts.task_agent import TaskAgentNativeAttempt, TaskAgentPlanAdmission
from gridcrew_contracts.task_publication_previews import TaskPublicationPreviewRequest
from temporalio import activity
from temporalio.api.enums.v1 import PendingActivityState
from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.common import QueryRejectCondition
from temporalio.exceptions import TemporalError
from temporalio.service import RPCError

from gridcrew_temporal_workflows.constants import (
    TASK_TOOL_TASK_QUEUE,
    TASK_WORKFLOW_NAME,
    TASK_WORKFLOW_TASK_QUEUE,
)
from gridcrew_temporal_workflows.task_agent import (
    PUBLICATION_PREVIEW,
    PUBLICATION_PREVIEW_ADMISSION_QUERY,
)


class TemporalTaskPublicationPreviewVerifier:
    def __init__(self, client: Client) -> None:
        self.client = client

    def _activity(self, binding: ModelExecutionBinding) -> activity.Info:
        if not activity.in_activity():
            raise ModelExecutionProofRejected("task.preview.activity_required")
        info = activity.info()
        if (
            binding.workflow_type != TASK_WORKFLOW_NAME
            or binding.workflow_task_queue != TASK_WORKFLOW_TASK_QUEUE
            or (
                info.namespace,
                info.workflow_namespace,
                self.client.namespace,
                info.workflow_id,
                info.workflow_run_id,
                info.workflow_type,
                info.activity_type,
                info.task_queue,
                info.attempt,
            )
            != (
                binding.namespace,
                binding.namespace,
                binding.namespace,
                binding.workflow_id,
                binding.run_id,
                binding.workflow_type,
                PUBLICATION_PREVIEW,
                TASK_TOOL_TASK_QUEUE,
                1,
            )
            or info.is_local
            or not info.task_token
            or info.heartbeat_timeout is None
            or not timedelta(0) < info.heartbeat_timeout <= timedelta(seconds=10)
            or info.start_to_close_timeout is None
            or not timedelta(0) < info.start_to_close_timeout <= timedelta(seconds=60)
            or info.schedule_to_close_timeout is None
            or not timedelta(0) < info.schedule_to_close_timeout <= timedelta(seconds=180)
            or info.retry_policy is None
            or info.retry_policy.maximum_attempts != 1
            or activity.is_cancelled()
            or activity.is_worker_shutdown()
        ):
            raise ModelExecutionProofRejected("task.preview.native_context_mismatch")
        return info

    async def verify(
        self, binding: ModelExecutionBinding, request: TaskPublicationPreviewRequest
    ) -> None:
        await self.native_attempt(binding, request)

    async def native_attempt(
        self, binding: ModelExecutionBinding, request: TaskPublicationPreviewRequest
    ) -> TaskAgentNativeAttempt:
        request = TaskPublicationPreviewRequest.model_validate(request.model_dump())
        info = self._activity(binding)
        inputs = request.opening.decision.inputs
        if binding.run_generation != inputs.context.run_generation:
            raise ModelExecutionProofRejected("task.preview.generation_mismatch")
        handle = self.client.get_workflow_handle(binding.workflow_id, run_id=binding.run_id)
        try:
            async with asyncio.timeout(5):
                state = await handle.query(
                    PUBLICATION_PREVIEW_ADMISSION_QUERY,
                    result_type=TaskAgentPlanAdmission,
                    reject_condition=QueryRejectCondition.NOT_OPEN,
                    rpc_timeout=timedelta(seconds=2),
                )
                state = TaskAgentPlanAdmission.model_validate(state)
                self._activity(binding)
                if (
                    state.request_checksum != request.checksum
                    or state.activity_id != info.activity_id
                    or state.workflow_build_id != binding.workflow_build_id
                    or state.run_generation != binding.run_generation
                    or state.cancel_requested
                    or state.deadline != inputs.deadline
                    or datetime.now(UTC) >= state.deadline
                ):
                    raise ModelExecutionProofRejected("task.preview.step_mismatch")
                description = await handle.describe(rpc_timeout=timedelta(seconds=2))
        except ModelExecutionProofRejected:
            raise
        except (RPCError, TemporalError, TimeoutError, ValueError, TypeError):
            raise ModelExecutionProofRejected("task.preview.native_unavailable") from None
        if (
            description.namespace,
            description.id,
            description.run_id,
            description.workflow_type,
            description.task_queue,
            description.status,
        ) != (
            binding.namespace,
            binding.workflow_id,
            binding.run_id,
            binding.workflow_type,
            binding.workflow_task_queue,
            WorkflowExecutionStatus.RUNNING,
        ):
            raise ModelExecutionProofRejected("task.preview.run_mismatch")
        pending = [
            p
            for p in description.raw_description.pending_activities
            if p.activity_id == info.activity_id
        ]
        if (
            len(pending) != 1
            or pending[0].activity_type.name != PUBLICATION_PREVIEW
            or pending[0].attempt != 1
            or pending[0].maximum_attempts != 1
            or pending[0].paused
            or pending[0].state != PendingActivityState.PENDING_ACTIVITY_STATE_STARTED
        ):
            raise ModelExecutionProofRejected("task.preview.attempt_not_pending")
        self._activity(binding)
        if datetime.now(UTC) >= state.deadline:
            raise ModelExecutionProofRejected("task.preview.deadline_expired")
        return TaskAgentNativeAttempt(
            binding=binding,
            activity_id=info.activity_id,
            attempt=info.attempt,
            request_checksum=request.checksum,
        )
