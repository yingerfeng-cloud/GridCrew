"""Prove exact plan-read/capability Activities in the existing native Task kernel."""

import asyncio
from datetime import UTC, datetime, timedelta

from gridcrew_contracts.execution import TaskWorkflowInput
from gridcrew_contracts.model_execution import ModelExecutionBinding, ModelExecutionProofRejected
from gridcrew_contracts.task_agent import (
    TaskAgentDecisionRequest,
    TaskAgentDeliveryAdmission,
    TaskAgentDeliveryRequest,
    TaskAgentNativeAttempt,
    TaskAgentPlanAdmission,
    TaskAgentStepAdmission,
    TaskAgentStepRequest,
    task_delivery_request_checksum,
    task_plan_request_checksum,
    task_step_request_checksum,
)
from gridcrew_contracts.task_agent_approval import (
    TaskAgentApprovalOpenRequest,
    task_agent_approval_open_checksum,
)
from gridcrew_contracts.task_agent_checkpoint import (
    TaskAgentCheckpointRequest,
    task_agent_checkpoint_checksum,
    task_agent_restore_checksum,
)
from gridcrew_contracts.task_agent_input_opening import (
    TaskAgentInputOpenAdmission,
    TaskAgentInputOpenRequest,
    task_agent_input_open_checksum,
)
from gridcrew_contracts.task_agent_resume import (
    TaskAgentResumeAdmission,
    TaskAgentResumeRequest,
    task_agent_resume_checksum,
)
from temporalio import activity
from temporalio.api.enums.v1 import PendingActivityState
from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.common import QueryRejectCondition
from temporalio.exceptions import TemporalError
from temporalio.service import RPCError

from gridcrew_temporal_workflows.approved_agent_execution import verify_approved_execution
from gridcrew_temporal_workflows.constants import (
    TASK_ARTIFACT_TASK_QUEUE,
    TASK_CONTROL_TASK_QUEUE,
    TASK_TOOL_TASK_QUEUE,
    TASK_WORKFLOW_NAME,
    TASK_WORKFLOW_TASK_QUEUE,
)
from gridcrew_temporal_workflows.task_agent import (
    APPROVAL_OPEN_ADMISSION_QUERY,
    CHECKPOINT,
    CHECKPOINT_ADMISSION_QUERY,
    DELIVER,
    DELIVERY_ADMISSION_QUERY,
    EXECUTE_STEP,
    INPUT_OPEN_ADMISSION_QUERY,
    LOAD_PLAN,
    OPEN_INPUT,
    PLAN_ADMISSION_QUERY,
    PREPARE_APPROVAL,
    RESTORE,
    RESTORE_ADMISSION_QUERY,
    RESUME_ADMISSION_QUERY,
    RESUME_INPUT,
    STEP_ADMISSION_QUERY,
    STEP_ADMISSION_QUERY_V2,
)


def _activity(
    binding: ModelExecutionBinding,
    client: Client,
    *,
    step: bool = False,
    delivery: bool = False,
    opening: bool = False,
    resuming: bool = False,
    checkpointing: bool = False,
    restoring: bool = False,
    approval_opening: bool = False,
) -> activity.Info:
    prefix = (
        "task.approval_prepare"
        if approval_opening
        else "task.checkpoint"
        if checkpointing
        else "task.restore"
        if restoring
        else "task.resume"
        if resuming
        else "task.input_open"
        if opening
        else "task.delivery"
        if delivery
        else "task.step"
        if step
        else "task.plan"
    )
    attempts = {1, 2, 3, 4} if delivery else {1, 2, 3}
    if not activity.in_activity():
        raise ModelExecutionProofRejected(prefix + ".activity_required")
    info = activity.info()
    if (
        binding.workflow_type != TASK_WORKFLOW_NAME
        or binding.workflow_task_queue != TASK_WORKFLOW_TASK_QUEUE
        or info.is_local
        or not info.task_token
        or info.attempt not in attempts
        or info.heartbeat_timeout is None
        or not timedelta(0)
        < info.heartbeat_timeout
        <= timedelta(seconds=10 if step or delivery else 5)
        or info.start_to_close_timeout is None
        or not timedelta(0)
        < info.start_to_close_timeout
        <= timedelta(seconds=60 if step or delivery else 10)
        or info.schedule_to_close_timeout is None
        or not timedelta(0)
        < info.schedule_to_close_timeout
        <= timedelta(seconds=300 if delivery else 180 if step else 30)
        or (info.retry_policy is not None and info.retry_policy.maximum_attempts not in attempts)
        or info.activity_type
        != (
            PREPARE_APPROVAL
            if approval_opening
            else CHECKPOINT
            if checkpointing
            else RESTORE
            if restoring
            else RESUME_INPUT
            if resuming
            else OPEN_INPUT
            if opening
            else DELIVER
            if delivery
            else EXECUTE_STEP
            if step
            else LOAD_PLAN
        )
        or info.task_queue
        not in (
            {TASK_ARTIFACT_TASK_QUEUE}
            if delivery
            else {TASK_CONTROL_TASK_QUEUE, TASK_TOOL_TASK_QUEUE}
            if step
            else {TASK_CONTROL_TASK_QUEUE}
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
    def __init__(
        self,
        client: Client,
        *,
        step: bool,
        delivery: bool = False,
        opening: bool = False,
        resuming: bool = False,
        checkpointing: bool = False,
        restoring: bool = False,
        approval_opening: bool = False,
    ) -> None:
        if sum((step, delivery, opening, resuming, checkpointing, restoring, approval_opening)) > 1:
            raise ValueError("Native proof must name exactly one Activity category")
        self._client, self._step, self._delivery = client, step, delivery
        self._opening, self._resuming = opening, resuming
        self._checkpointing, self._restoring = checkpointing, restoring
        self._approval_opening = approval_opening

    async def verify(
        self,
        binding: ModelExecutionBinding,
        request: TaskAgentDecisionRequest
        | TaskAgentStepRequest
        | TaskAgentDeliveryRequest
        | TaskAgentInputOpenRequest
        | TaskAgentResumeRequest
        | TaskAgentCheckpointRequest
        | TaskAgentApprovalOpenRequest
        | TaskWorkflowInput,
    ) -> None:
        await self._verified(binding, request)

    async def _verified(
        self,
        binding: ModelExecutionBinding,
        request: TaskAgentDecisionRequest
        | TaskAgentStepRequest
        | TaskAgentDeliveryRequest
        | TaskAgentInputOpenRequest
        | TaskAgentResumeRequest
        | TaskAgentCheckpointRequest
        | TaskAgentApprovalOpenRequest
        | TaskWorkflowInput,
    ) -> activity.Info:
        step = self._step
        delivery = self._delivery
        opening, resuming = self._opening, self._resuming
        checkpointing, restoring = self._checkpointing, self._restoring
        approval_opening = self._approval_opening
        prefix = (
            "task.approval_prepare"
            if approval_opening
            else "task.checkpoint"
            if checkpointing
            else "task.restore"
            if restoring
            else "task.resume"
            if resuming
            else "task.input_open"
            if opening
            else "task.delivery"
            if delivery
            else "task.step"
            if step
            else "task.plan"
        )
        info = _activity(
            binding,
            self._client,
            step=step,
            delivery=delivery,
            opening=opening,
            resuming=resuming,
            checkpointing=checkpointing,
            restoring=restoring,
            approval_opening=approval_opening,
        )
        try:
            opening_deadline = None
            if approval_opening:
                if not isinstance(request, TaskAgentApprovalOpenRequest):
                    raise ModelExecutionProofRejected(prefix + ".request_type_mismatch")
                request = TaskAgentApprovalOpenRequest.model_validate(request.model_dump())
                generation = request.decision.inputs.context.run_generation
                checksum = task_agent_approval_open_checksum(request)
                opening_deadline = request.decision.inputs.deadline
            elif checkpointing:
                if not isinstance(request, TaskAgentCheckpointRequest):
                    raise ModelExecutionProofRejected(prefix + ".request_type_mismatch")
                request = TaskAgentCheckpointRequest.model_validate(request.model_dump())
                generation = request.bootstrap.inputs.context.run_generation
                checksum = task_agent_checkpoint_checksum(request)
                opening_deadline = request.bootstrap.inputs.deadline
            elif restoring:
                if not isinstance(request, TaskWorkflowInput) or request.agent_continuation is None:
                    raise ModelExecutionProofRejected(prefix + ".request_type_mismatch")
                request = TaskWorkflowInput.model_validate(request.model_dump())
                assert request.agent_continuation is not None
                generation = request.run_generation
                checksum = task_agent_restore_checksum(request)
                opening_deadline = request.agent_continuation.deadline
            elif resuming:
                if not isinstance(request, TaskAgentResumeRequest):
                    raise ModelExecutionProofRejected(prefix + ".request_type_mismatch")
                request = TaskAgentResumeRequest.model_validate(request.model_dump())
                generation = request.previous.inputs.context.run_generation
                checksum = task_agent_resume_checksum(request)
                opening_deadline = request.deadline
                if datetime.now(UTC) >= opening_deadline:
                    raise ModelExecutionProofRejected(prefix + ".deadline_expired")
            elif opening:
                if not isinstance(request, TaskAgentInputOpenRequest):
                    raise ModelExecutionProofRejected(prefix + ".request_type_mismatch")
                request = TaskAgentInputOpenRequest.model_validate(request.model_dump())
                generation = request.decision.inputs.context.run_generation
                checksum = task_agent_input_open_checksum(request)
                opening_deadline = request.decision.inputs.deadline
                if datetime.now(UTC) >= opening_deadline:
                    raise ModelExecutionProofRejected(prefix + ".deadline_expired")
            elif delivery:
                if not isinstance(request, TaskAgentDeliveryRequest):
                    raise ModelExecutionProofRejected(prefix + ".request_type_mismatch")
                request = TaskAgentDeliveryRequest.model_validate(request.model_dump())
                generation = request.decision.inputs.context.run_generation
                checksum = task_delivery_request_checksum(request)
                opening_deadline = (
                    request.execution_deadline if request.approval is not None else None
                )
            elif step:
                if not isinstance(request, TaskAgentStepRequest):
                    raise ModelExecutionProofRejected(prefix + ".request_type_mismatch")
                request = TaskAgentStepRequest.model_validate(request.model_dump())
                generation = request.decision.inputs.context.run_generation
                checksum = task_step_request_checksum(request)
                opening_deadline = (
                    request.execution_deadline if request.approval is not None else None
                )
            else:
                if not isinstance(request, TaskAgentDecisionRequest):
                    raise ModelExecutionProofRejected(prefix + ".request_type_mismatch")
                request = TaskAgentDecisionRequest.model_validate(request.model_dump())
                generation = request.inputs.context.run_generation
                checksum = task_plan_request_checksum(request)
            if generation != binding.run_generation:
                raise ModelExecutionProofRejected(prefix + ".generation_mismatch")
            handle = self._client.get_workflow_handle(binding.workflow_id, run_id=binding.run_id)
            parallel_protocol = (
                step
                and isinstance(request, TaskAgentStepRequest)
                and request.decision.read_execution_profile is not None
            )
            async with asyncio.timeout(5):
                state = await handle.query(
                    APPROVAL_OPEN_ADMISSION_QUERY
                    if approval_opening
                    else CHECKPOINT_ADMISSION_QUERY
                    if checkpointing
                    else RESTORE_ADMISSION_QUERY
                    if restoring
                    else RESUME_ADMISSION_QUERY
                    if resuming
                    else INPUT_OPEN_ADMISSION_QUERY
                    if opening
                    else DELIVERY_ADMISSION_QUERY
                    if delivery
                    else STEP_ADMISSION_QUERY_V2
                    if parallel_protocol
                    else STEP_ADMISSION_QUERY
                    if step
                    else PLAN_ADMISSION_QUERY,
                    result_type=TaskAgentPlanAdmission
                    if checkpointing or restoring or approval_opening
                    else TaskAgentResumeAdmission
                    if resuming
                    else TaskAgentInputOpenAdmission
                    if opening
                    else TaskAgentDeliveryAdmission
                    if delivery
                    else TaskAgentStepAdmission
                    if step
                    else TaskAgentPlanAdmission,
                    args=[info.activity_id] if parallel_protocol else [],
                    reject_condition=QueryRejectCondition.NOT_OPEN,
                    rpc_timeout=timedelta(seconds=2),
                )
                state = (
                    TaskAgentPlanAdmission
                    if checkpointing or restoring or approval_opening
                    else TaskAgentResumeAdmission
                    if resuming
                    else TaskAgentInputOpenAdmission
                    if opening
                    else TaskAgentDeliveryAdmission
                    if delivery
                    else TaskAgentStepAdmission
                    if step
                    else TaskAgentPlanAdmission
                ).model_validate(state)
                if (
                    state.request_checksum != checksum
                    or state.activity_id != info.activity_id
                    or state.workflow_build_id != binding.workflow_build_id
                    or state.run_generation != binding.run_generation
                    or state.cancel_requested
                    or datetime.now(UTC) >= state.deadline
                    or (opening_deadline is not None and state.deadline != opening_deadline)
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
            or pending[0].activity_type.name
            != (
                PREPARE_APPROVAL
                if approval_opening
                else CHECKPOINT
                if checkpointing
                else RESTORE
                if restoring
                else RESUME_INPUT
                if resuming
                else OPEN_INPUT
                if opening
                else DELIVER
                if delivery
                else EXECUTE_STEP
                if step
                else LOAD_PLAN
            )
            or pending[0].attempt != info.attempt
            or pending[0].maximum_attempts not in ({1, 2, 3, 4} if delivery else {1, 2, 3})
            or info.attempt > pending[0].maximum_attempts
            or pending[0].paused
            or pending[0].state != PendingActivityState.PENDING_ACTIVITY_STATE_STARTED
        ):
            raise ModelExecutionProofRejected(prefix + ".attempt_not_pending")
        _activity(
            binding,
            self._client,
            step=step,
            delivery=delivery,
            opening=opening,
            resuming=resuming,
            checkpointing=checkpointing,
            restoring=restoring,
            approval_opening=approval_opening,
        )
        if datetime.now(UTC) >= state.deadline:
            raise ModelExecutionProofRejected(prefix + ".deadline_expired")
        if (
            isinstance(request, TaskAgentStepRequest | TaskAgentDeliveryRequest)
            and request.approval is not None
        ):
            await verify_approved_execution(self._client, binding, request, description)
        return _activity(
            binding,
            self._client,
            step=step,
            delivery=delivery,
            opening=opening,
            resuming=resuming,
            checkpointing=checkpointing,
            restoring=restoring,
            approval_opening=approval_opening,
        )


class TemporalTaskAgentDeliveryVerifier(_TemporalTaskAgentVerifier):
    def __init__(self, client: Client) -> None:
        super().__init__(client, step=False, delivery=True)


class TemporalTaskAgentInputOpenVerifier(_TemporalTaskAgentVerifier):
    def __init__(self, client: Client) -> None:
        super().__init__(client, step=False, opening=True)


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


class TemporalTaskAgentResumeVerifier(_TemporalTaskAgentVerifier):
    def __init__(self, client: Client) -> None:
        super().__init__(client, step=False, resuming=True)


class TemporalTaskAgentCheckpointVerifier(_TemporalTaskAgentVerifier):
    def __init__(self, client: Client) -> None:
        super().__init__(client, step=False, checkpointing=True)


class TemporalTaskAgentRestoreVerifier(_TemporalTaskAgentVerifier):
    def __init__(self, client: Client) -> None:
        super().__init__(client, step=False, restoring=True)


class TemporalTaskAgentApprovalOpenVerifier(_TemporalTaskAgentVerifier):
    def __init__(self, client: Client) -> None:
        super().__init__(client, step=False, approval_opening=True)
