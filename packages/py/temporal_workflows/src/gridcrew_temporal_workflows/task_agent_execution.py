"""Prove an exact plan-read Activity in the existing native Task kernel."""

import asyncio
from datetime import UTC, datetime, timedelta

from gridcrew_contracts.model_execution import ModelExecutionBinding, ModelExecutionProofRejected
from gridcrew_contracts.task_agent import (
    TaskAgentDecisionRequest,
    TaskAgentPlanAdmission,
    task_plan_request_checksum,
)
from temporalio import activity
from temporalio.api.enums.v1 import PendingActivityState
from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.common import QueryRejectCondition
from temporalio.exceptions import TemporalError
from temporalio.service import RPCError

from gridcrew_temporal_workflows.constants import (
    TASK_CONTROL_TASK_QUEUE,
    TASK_WORKFLOW_NAME,
    TASK_WORKFLOW_TASK_QUEUE,
)
from gridcrew_temporal_workflows.task_agent import LOAD_PLAN, PLAN_ADMISSION_QUERY


def _activity(binding: ModelExecutionBinding, client: Client) -> activity.Info:
    if not activity.in_activity():
        raise ModelExecutionProofRejected("task.plan.activity_required")
    info = activity.info()
    if (
        binding.workflow_type != TASK_WORKFLOW_NAME
        or binding.workflow_task_queue != TASK_WORKFLOW_TASK_QUEUE
        or info.is_local
        or not info.task_token
        or info.attempt not in {1, 2, 3}
        or info.heartbeat_timeout is None
        or not timedelta(0) < info.heartbeat_timeout <= timedelta(seconds=5)
        or info.start_to_close_timeout is None
        or not timedelta(0) < info.start_to_close_timeout <= timedelta(seconds=10)
        or info.schedule_to_close_timeout is None
        or not timedelta(0) < info.schedule_to_close_timeout <= timedelta(seconds=30)
        or (info.retry_policy is not None and info.retry_policy.maximum_attempts not in {1, 2, 3})
        or info.activity_type != LOAD_PLAN
        or info.task_queue != TASK_CONTROL_TASK_QUEUE
        or (
            info.namespace,
            info.workflow_namespace,
            client.namespace,
            info.workflow_id,
            info.workflow_run_id,
            info.workflow_type,
        )
        != (
            binding.namespace,
            binding.namespace,
            binding.namespace,
            binding.workflow_id,
            binding.run_id,
            binding.workflow_type,
        )
        or activity.is_cancelled()
        or activity.is_worker_shutdown()
    ):
        raise ModelExecutionProofRejected("task.plan.native_context_mismatch")
    return info


class TemporalTaskAgentPlanVerifier:
    def __init__(self, client: Client) -> None:
        self._client = client

    async def verify(
        self, binding: ModelExecutionBinding, request: TaskAgentDecisionRequest
    ) -> None:
        info = _activity(binding, self._client)
        try:
            request = TaskAgentDecisionRequest.model_validate(request.model_dump())
            if request.inputs.context.run_generation != binding.run_generation:
                raise ModelExecutionProofRejected("task.plan.generation_mismatch")
            handle = self._client.get_workflow_handle(binding.workflow_id, run_id=binding.run_id)
            async with asyncio.timeout(5):
                state = await handle.query(
                    PLAN_ADMISSION_QUERY,
                    result_type=TaskAgentPlanAdmission,
                    reject_condition=QueryRejectCondition.NOT_OPEN,
                    rpc_timeout=timedelta(seconds=2),
                )
                state = TaskAgentPlanAdmission.model_validate(state)
                if (
                    state.request_checksum != task_plan_request_checksum(request)
                    or state.activity_id != info.activity_id
                    or state.workflow_build_id != binding.workflow_build_id
                    or state.run_generation != binding.run_generation
                    or state.cancel_requested
                    or datetime.now(UTC) >= state.deadline
                ):
                    raise ModelExecutionProofRejected("task.plan.step_mismatch")
                description = await handle.describe(rpc_timeout=timedelta(seconds=2))
        except ModelExecutionProofRejected:
            raise
        except (RPCError, TemporalError, TimeoutError, ValueError, TypeError):
            raise ModelExecutionProofRejected("task.plan.native_unavailable") from None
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
            raise ModelExecutionProofRejected("task.plan.run_mismatch")
        pending = [
            v
            for v in description.raw_description.pending_activities
            if v.activity_id == info.activity_id
        ]
        if (
            len(pending) != 1
            or pending[0].activity_type.name != LOAD_PLAN
            or pending[0].attempt != info.attempt
            or pending[0].maximum_attempts not in {1, 2, 3}
            or info.attempt > pending[0].maximum_attempts
            or pending[0].paused
            or pending[0].state != PendingActivityState.PENDING_ACTIVITY_STATE_STARTED
        ):
            raise ModelExecutionProofRejected("task.plan.attempt_not_pending")
        _activity(binding, self._client)
        if datetime.now(UTC) >= state.deadline:
            raise ModelExecutionProofRejected("task.plan.deadline_expired")
