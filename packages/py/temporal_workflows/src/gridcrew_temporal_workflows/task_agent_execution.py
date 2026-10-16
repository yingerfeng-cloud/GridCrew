"""Prove exact plan-read/capability Activities in the existing native Task kernel."""

import asyncio
from datetime import UTC, datetime, timedelta

from gridcrew_contracts.model_execution import ModelExecutionBinding, ModelExecutionProofRejected
from gridcrew_contracts.task_agent import (
    TaskAgentDecisionRequest,
    TaskAgentNativeAttempt,
    TaskAgentPlanAdmission,
    TaskAgentStepAdmission,
    TaskAgentStepRequest,
    task_plan_request_checksum,
    task_step_request_checksum,
)
from temporalio import activity
from temporalio.api.enums.v1 import PendingActivityState
from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.common import QueryRejectCondition
from temporalio.exceptions import TemporalError
from temporalio.service import RPCError

from gridcrew_temporal_workflows.constants import (
    TASK_CONTROL_TASK_QUEUE,
    TASK_TOOL_TASK_QUEUE,
    TASK_WORKFLOW_NAME,
    TASK_WORKFLOW_TASK_QUEUE,
)
from gridcrew_temporal_workflows.task_agent import (
    EXECUTE_STEP,
    LOAD_PLAN,
    PLAN_ADMISSION_QUERY,
    STEP_ADMISSION_QUERY,
)


def _activity(
    binding: ModelExecutionBinding, client: Client, *, step: bool = False
) -> activity.Info:
    prefix = "task.step" if step else "task.plan"
    if not activity.in_activity():
        raise ModelExecutionProofRejected(prefix + ".activity_required")
    info = activity.info()
    if (
        binding.workflow_type != TASK_WORKFLOW_NAME
        or binding.workflow_task_queue != TASK_WORKFLOW_TASK_QUEUE
        or info.is_local
        or not info.task_token
        or info.attempt not in {1, 2, 3}
        or info.heartbeat_timeout is None
        or not timedelta(0) < info.heartbeat_timeout <= timedelta(seconds=10 if step else 5)
        or info.start_to_close_timeout is None
        or not timedelta(0) < info.start_to_close_timeout <= timedelta(seconds=60 if step else 10)
        or info.schedule_to_close_timeout is None
        or not timedelta(0)
        < info.schedule_to_close_timeout
        <= timedelta(seconds=180 if step else 30)
        or (info.retry_policy is not None and info.retry_policy.maximum_attempts not in {1, 2, 3})
        or info.activity_type != (EXECUTE_STEP if step else LOAD_PLAN)
        or info.task_queue
        not in (
            {TASK_CONTROL_TASK_QUEUE, TASK_TOOL_TASK_QUEUE} if step else {TASK_CONTROL_TASK_QUEUE}
        )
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
        raise ModelExecutionProofRejected(prefix + ".native_context_mismatch")
    return info


class _TemporalTaskAgentVerifier:
    def __init__(self, client: Client, *, step: bool) -> None:
        self._client, self._step = client, step

    async def verify(
        self,
        binding: ModelExecutionBinding,
        request: TaskAgentDecisionRequest | TaskAgentStepRequest,
    ) -> None:
        await self._verified(binding, request)

    async def _verified(
        self,
        binding: ModelExecutionBinding,
        request: TaskAgentDecisionRequest | TaskAgentStepRequest,
    ) -> activity.Info:
        step = self._step
        prefix = "task.step" if step else "task.plan"
        info = _activity(binding, self._client, step=step)
        try:
            if step:
                if not isinstance(request, TaskAgentStepRequest):
                    raise ModelExecutionProofRejected(prefix + ".request_type_mismatch")
                request = TaskAgentStepRequest.model_validate(request.model_dump())
                generation = request.decision.inputs.context.run_generation
                checksum = task_step_request_checksum(request)
            else:
                if not isinstance(request, TaskAgentDecisionRequest):
                    raise ModelExecutionProofRejected(prefix + ".request_type_mismatch")
                request = TaskAgentDecisionRequest.model_validate(request.model_dump())
                generation = request.inputs.context.run_generation
                checksum = task_plan_request_checksum(request)
            if generation != binding.run_generation:
                raise ModelExecutionProofRejected(prefix + ".generation_mismatch")
            handle = self._client.get_workflow_handle(binding.workflow_id, run_id=binding.run_id)
            async with asyncio.timeout(5):
                state = await handle.query(
                    STEP_ADMISSION_QUERY if step else PLAN_ADMISSION_QUERY,
                    result_type=TaskAgentStepAdmission if step else TaskAgentPlanAdmission,
                    reject_condition=QueryRejectCondition.NOT_OPEN,
                    rpc_timeout=timedelta(seconds=2),
                )
                state = (TaskAgentStepAdmission if step else TaskAgentPlanAdmission).model_validate(
                    state
                )
                if (
                    state.request_checksum != checksum
                    or state.activity_id != info.activity_id
                    or state.workflow_build_id != binding.workflow_build_id
                    or state.run_generation != binding.run_generation
                    or state.cancel_requested
                    or datetime.now(UTC) >= state.deadline
                    or (
                        isinstance(state, TaskAgentStepAdmission)
                        and state.task_queue != info.task_queue
                    )
                ):
                    raise ModelExecutionProofRejected(prefix + ".step_mismatch")
                description = await handle.describe(rpc_timeout=timedelta(seconds=2))
        except ModelExecutionProofRejected:
            raise
        except (RPCError, TemporalError, TimeoutError, ValueError, TypeError):
            raise ModelExecutionProofRejected(prefix + ".native_unavailable") from None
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
            raise ModelExecutionProofRejected(prefix + ".run_mismatch")
        pending = [
            v
            for v in description.raw_description.pending_activities
            if v.activity_id == info.activity_id
        ]
        if (
            len(pending) != 1
            or pending[0].activity_type.name != (EXECUTE_STEP if step else LOAD_PLAN)
            or pending[0].attempt != info.attempt
            or pending[0].maximum_attempts not in {1, 2, 3}
            or info.attempt > pending[0].maximum_attempts
            or pending[0].paused
            or pending[0].state != PendingActivityState.PENDING_ACTIVITY_STATE_STARTED
        ):
            raise ModelExecutionProofRejected(prefix + ".attempt_not_pending")
        _activity(binding, self._client, step=step)
        if datetime.now(UTC) >= state.deadline:
            raise ModelExecutionProofRejected(prefix + ".deadline_expired")
        return _activity(binding, self._client, step=step)


class TemporalTaskAgentPlanVerifier(_TemporalTaskAgentVerifier):
    def __init__(self, client: Client) -> None:
        super().__init__(client, step=False)


class TemporalTaskAgentStepVerifier(_TemporalTaskAgentVerifier):
    def __init__(self, client: Client) -> None:
        super().__init__(client, step=True)

    async def native_attempt(
        self, binding: ModelExecutionBinding, request: TaskAgentStepRequest
    ) -> TaskAgentNativeAttempt:
        info = await self._verified(binding, request)
        return TaskAgentNativeAttempt(
            binding=binding,
            activity_id=info.activity_id,
            attempt=info.attempt,
            request_checksum=task_step_request_checksum(request),
        )
