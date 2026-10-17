"""Prove a current review Activity and exact completed negative human child History."""

import asyncio
from datetime import UTC, datetime, timedelta

from gridcrew_contracts.model_execution import ModelExecutionBinding, ModelExecutionProofRejected
from gridcrew_contracts.task_agent import TaskAgentPlanAdmission
from gridcrew_contracts.task_agent_approval_round import TaskAgentApprovalWorkflowInput
from gridcrew_contracts.task_agent_review import TaskAgentReviewRequest, task_agent_review_checksum
from gridcrew_contracts.task_commands import ApprovalWorkflowOutcome
from temporalio import activity
from temporalio.api.enums.v1 import PendingActivityState
from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.common import QueryRejectCondition

from gridcrew_temporal_workflows.approval_cancellation import _history
from gridcrew_temporal_workflows.approval_escalation_history import verify_escalation_history
from gridcrew_temporal_workflows.constants import (
    APPROVAL_WORKFLOW_NAME,
    TASK_CONTROL_TASK_QUEUE,
    TASK_WORKFLOW_NAME,
    TASK_WORKFLOW_TASK_QUEUE,
)
from gridcrew_temporal_workflows.task_agent import REVIEW_ADMISSION_QUERY, REVIEW_INPUT


def _reject() -> ModelExecutionProofRejected:
    return ModelExecutionProofRejected("task.review.native_proof")


class TemporalTaskAgentReviewVerifier:
    def __init__(self, client: Client) -> None:
        self.client = client

    def _activity(self, binding: ModelExecutionBinding) -> activity.Info:
        if not activity.in_activity():
            raise _reject()
        info = activity.info()
        if (
            info.is_local
            or not info.task_token
            or not 1 <= info.attempt <= 3
            or info.activity_type != REVIEW_INPUT
            or info.task_queue != TASK_CONTROL_TASK_QUEUE
            or binding.workflow_type != TASK_WORKFLOW_NAME
            or binding.workflow_task_queue != TASK_WORKFLOW_TASK_QUEUE
            or (
                info.namespace,
                info.workflow_namespace,
                self.client.namespace,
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
                TASK_WORKFLOW_NAME,
            )
            or info.start_to_close_timeout is None
            or not timedelta(0) < info.start_to_close_timeout <= timedelta(seconds=10)
            or info.schedule_to_close_timeout is None
            or not timedelta(0) < info.schedule_to_close_timeout <= timedelta(seconds=30)
            or info.heartbeat_timeout is None
            or not timedelta(0) < info.heartbeat_timeout <= timedelta(seconds=5)
            or (
                info.retry_policy is not None
                and info.retry_policy.maximum_attempts not in {1, 2, 3}
            )
            or activity.is_cancelled()
            or activity.is_worker_shutdown()
        ):
            raise _reject()
        return info

    async def verify(self, binding: ModelExecutionBinding, request: TaskAgentReviewRequest) -> None:
        request = TaskAgentReviewRequest.model_validate(request.model_dump())
        if request.frame.parent != binding or datetime.now(UTC) >= request.deadline:
            raise _reject()
        info = self._activity(binding)
        try:
            async with asyncio.timeout(5):
                parent = self.client.get_workflow_handle(binding.workflow_id, run_id=binding.run_id)
                state = TaskAgentPlanAdmission.model_validate(
                    await parent.query(
                        REVIEW_ADMISSION_QUERY,
                        result_type=TaskAgentPlanAdmission,
                        reject_condition=QueryRejectCondition.NOT_OPEN,
                        rpc_timeout=timedelta(seconds=2),
                    )
                )
                if (
                    state.request_checksum,
                    state.activity_id,
                    state.workflow_build_id,
                    state.run_generation,
                    state.deadline,
                    state.cancel_requested,
                ) != (
                    task_agent_review_checksum(request),
                    info.activity_id,
                    binding.workflow_build_id,
                    binding.run_generation,
                    request.deadline,
                    False,
                ):
                    raise _reject()
                description = await parent.describe(rpc_timeout=timedelta(seconds=2))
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
                    TASK_WORKFLOW_NAME,
                    TASK_WORKFLOW_TASK_QUEUE,
                    WorkflowExecutionStatus.RUNNING,
                ):
                    raise _reject()
                pending = [
                    p
                    for p in description.raw_description.pending_activities
                    if p.activity_id == info.activity_id
                ]
                if (
                    len(pending) != 1
                    or pending[0].activity_type.name != REVIEW_INPUT
                    or pending[0].attempt != info.attempt
                    or pending[0].maximum_attempts not in {1, 2, 3}
                    or info.attempt > pending[0].maximum_attempts
                    or pending[0].paused
                    or pending[0].state != PendingActivityState.PENDING_ACTIVITY_STATE_STARTED
                ):
                    raise _reject()
                events = await _history(parent)
                scheduled = [
                    e
                    for e in events.values()
                    if e.HasField("activity_task_scheduled_event_attributes")
                    and e.activity_task_scheduled_event_attributes.activity_id == info.activity_id
                ]
                if len(scheduled) != 1:
                    raise _reject()
                event = scheduled[0]
                a = event.activity_task_scheduled_event_attributes
                if (a.activity_type.name, a.task_queue.name) != (
                    REVIEW_INPUT,
                    TASK_CONTROL_TASK_QUEUE,
                ):
                    raise _reject()
                task = events[a.workflow_task_completed_event_id]
                if (
                    not task.HasField("workflow_task_completed_event_attributes")
                    or task.workflow_task_completed_event_attributes.worker_version.build_id
                    != binding.workflow_build_id
                ):
                    raise _reject()
                resumed = events[task.workflow_task_completed_event_attributes.started_event_id]
                if resumed.event_time.ToDatetime(tzinfo=UTC) != request.resumed_at:
                    raise _reject()
                inputs = await self.client.data_converter.decode(
                    a.input.payloads, [TaskAgentReviewRequest]
                )
                if len(inputs) != 1 or TaskAgentReviewRequest.model_validate(inputs[0]) != request:
                    raise _reject()
                f = request.frame
                initiated = [
                    e
                    for e in events.values()
                    if e.HasField("start_child_workflow_execution_initiated_event_attributes")
                    and e.start_child_workflow_execution_initiated_event_attributes.workflow_id
                    == f.child_workflow_id
                ]
                if len(initiated) != 1:
                    raise _reject()
                init = initiated[0]
                attr = init.start_child_workflow_execution_initiated_event_attributes
                if (attr.workflow_type.name, attr.task_queue.name) != (
                    APPROVAL_WORKFLOW_NAME,
                    TASK_WORKFLOW_TASK_QUEUE,
                ):
                    raise _reject()
                frames = await self.client.data_converter.decode(
                    attr.input.payloads, [TaskAgentApprovalWorkflowInput]
                )
                if (
                    len(frames) != 1
                    or TaskAgentApprovalWorkflowInput.model_validate(frames[0]) != f
                ):
                    raise _reject()
                pause_task = events[attr.workflow_task_completed_event_id]
                if f.preparation.escalation_origin is not None:
                    paused_at = await verify_escalation_history(
                        self.client,
                        binding,
                        events,
                        f.preparation.escalation_origin,
                        current_child_initiated_id=init.event_id,
                        current_preparation_checksum=f.preparation.document_checksum,
                        deadline_at=f.deadline_at,
                    )
                else:
                    paused = events[
                        pause_task.workflow_task_completed_event_attributes.started_event_id
                    ]
                    paused_at = paused.event_time.ToDatetime(tzinfo=UTC)
                if paused_at != request.paused_at:
                    raise _reject()
                completed = [
                    e
                    for e in events.values()
                    if e.HasField("child_workflow_execution_completed_event_attributes")
                    and e.child_workflow_execution_completed_event_attributes.initiated_event_id
                    == init.event_id
                ]
                if (
                    len(completed) != 1
                    or not init.event_id < completed[0].event_id < event.event_id
                ):
                    raise _reject()
                result = completed[0].child_workflow_execution_completed_event_attributes
                if (result.workflow_execution.workflow_id, result.workflow_execution.run_id) != (
                    f.child_workflow_id,
                    request.child_run_id,
                ):
                    raise _reject()
                outcomes = await self.client.data_converter.decode(
                    result.result.payloads, [ApprovalWorkflowOutcome]
                )
                if (
                    len(outcomes) != 1
                    or ApprovalWorkflowOutcome.model_validate(outcomes[0]) != request.outcome
                ):
                    raise _reject()
                child = await self.client.get_workflow_handle(
                    f.child_workflow_id, run_id=request.child_run_id
                ).describe(rpc_timeout=timedelta(seconds=2))
                if (
                    child.namespace,
                    child.id,
                    child.run_id,
                    child.workflow_type,
                    child.task_queue,
                    child.status,
                ) != (
                    binding.namespace,
                    f.child_workflow_id,
                    request.child_run_id,
                    APPROVAL_WORKFLOW_NAME,
                    TASK_WORKFLOW_TASK_QUEUE,
                    WorkflowExecutionStatus.COMPLETED,
                ) or (
                    child.raw_description.workflow_execution_info.parent_execution.workflow_id,
                    child.raw_description.workflow_execution_info.parent_execution.run_id,
                ) != (binding.workflow_id, binding.run_id):
                    raise _reject()
                self._activity(binding)
                if datetime.now(UTC) >= request.deadline:
                    raise _reject()
        except ModelExecutionProofRejected:
            raise
        except Exception:
            raise _reject() from None
