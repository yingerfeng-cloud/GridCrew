"""Prove a current compensation Activity and the actual cancelled human child."""

import asyncio
from datetime import UTC, datetime, timedelta

from gridcrew_contracts import TaskWorkflowInput
from gridcrew_contracts.model_execution import ModelExecutionBinding, ModelExecutionProofRejected
from gridcrew_contracts.task_agent_approval_round import TaskAgentApprovalWorkflowInput
from temporalio import activity
from temporalio.api.enums.v1 import PendingActivityState
from temporalio.api.history.v1 import HistoryEvent
from temporalio.client import Client, WorkflowExecutionStatus, WorkflowHandle
from temporalio.common import QueryRejectCondition

from gridcrew_temporal_workflows.constants import (
    APPROVAL_WORKFLOW_NAME,
    TASK_COMPENSATE_ACTIVITY_NAME,
    TASK_CONTROL_TASK_QUEUE,
    TASK_WORKFLOW_NAME,
    TASK_WORKFLOW_TASK_QUEUE,
)
from gridcrew_temporal_workflows.task_agent import COMPENSATE


def _reject() -> ModelExecutionProofRejected:
    return ModelExecutionProofRejected("approval.cancellation.native_proof")


async def _history(handle: WorkflowHandle) -> dict[int, HistoryEvent]:  # type: ignore[type-arg]
    events: dict[int, HistoryEvent] = {}
    size = 0
    previous = 0
    async for e in handle.fetch_history_events(page_size=100, rpc_timeout=timedelta(seconds=2)):
        size += e.ByteSize()
        if len(events) >= 4096 or size > 4 * 1024 * 1024 or e.event_id <= previous:
            raise _reject()
        events[e.event_id] = e
        previous = e.event_id
    return events


class TemporalApprovalCancellationVerifier:
    def __init__(self, client: Client) -> None:
        self.client = client

    def _activity(self, binding: ModelExecutionBinding) -> activity.Info:
        if not activity.in_activity():
            raise _reject()
        info = activity.info()
        if (
            info.is_local
            or not info.task_token
            or not 1 <= info.attempt <= 6
            or info.activity_type not in {COMPENSATE, TASK_COMPENSATE_ACTIVITY_NAME}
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
            or not timedelta(0) < info.start_to_close_timeout <= timedelta(seconds=60)
            or info.schedule_to_close_timeout is None
            or not timedelta(0) < info.schedule_to_close_timeout <= timedelta(seconds=600)
            or info.heartbeat_timeout is None
            or not timedelta(0) < info.heartbeat_timeout <= timedelta(seconds=10)
            or (info.retry_policy is not None and info.retry_policy.maximum_attempts != 6)
            or activity.is_cancelled()
            or activity.is_worker_shutdown()
        ):
            raise _reject()
        return info

    async def verify_task(self, binding: ModelExecutionBinding, request: TaskWorkflowInput) -> None:
        info = self._activity(binding)
        if request.projection_sequence is None or request.run_generation != binding.run_generation:
            raise _reject()
        try:
            async with asyncio.timeout(5):
                handle = self.client.get_workflow_handle(binding.workflow_id, run_id=binding.run_id)
                state = await handle.query(
                    "state",
                    result_type=dict,
                    reject_condition=QueryRejectCondition.NOT_OPEN,
                    rpc_timeout=timedelta(seconds=2),
                )
                description = await handle.describe(rpc_timeout=timedelta(seconds=2))
                if (
                    not isinstance(state, dict)
                    or state.get("phase") != "compensating"
                    or state.get("run_generation") != binding.run_generation
                    or type(state.get("projection_sequence")) is not int
                    or state["projection_sequence"] < request.projection_sequence
                    or (
                        description.namespace,
                        description.id,
                        description.run_id,
                        description.workflow_type,
                        description.task_queue,
                        description.status,
                    )
                    != (
                        binding.namespace,
                        binding.workflow_id,
                        binding.run_id,
                        TASK_WORKFLOW_NAME,
                        TASK_WORKFLOW_TASK_QUEUE,
                        WorkflowExecutionStatus.RUNNING,
                    )
                ):
                    raise _reject()
                pending = [
                    p
                    for p in description.raw_description.pending_activities
                    if p.activity_id == info.activity_id
                ]
                if (
                    len(pending) != 1
                    or pending[0].activity_type.name != info.activity_type
                    or pending[0].attempt != info.attempt
                    or pending[0].maximum_attempts != 6
                    or pending[0].paused
                    or pending[0].state != PendingActivityState.PENDING_ACTIVITY_STATE_STARTED
                ):
                    raise _reject()
                events = await _history(handle)
                scheduled = [
                    e
                    for e in events.values()
                    if e.HasField("activity_task_scheduled_event_attributes")
                    and e.activity_task_scheduled_event_attributes.activity_id == info.activity_id
                ]
                if len(scheduled) != 1:
                    raise _reject()
                attr = scheduled[0].activity_task_scheduled_event_attributes
                if (
                    attr.activity_type.name != info.activity_type
                    or attr.task_queue.name != TASK_CONTROL_TASK_QUEUE
                ):
                    raise _reject()
                complete = events[attr.workflow_task_completed_event_id]
                if (
                    not complete.HasField("workflow_task_completed_event_attributes")
                    or complete.workflow_task_completed_event_attributes.worker_version.build_id
                    != binding.workflow_build_id
                ):
                    raise _reject()
                values = await self.client.data_converter.decode(
                    attr.input.payloads, [TaskWorkflowInput]
                )
                if len(values) != 1 or TaskWorkflowInput.model_validate(values[0]) != request:
                    raise _reject()
                self._activity(binding)
        except ModelExecutionProofRejected:
            raise
        except Exception:
            raise _reject() from None

    async def cancelled_at(
        self, request: TaskAgentApprovalWorkflowInput, child_run_id: str
    ) -> datetime:
        binding = request.parent
        self._activity(binding)
        try:
            async with asyncio.timeout(5):
                events = await _history(
                    self.client.get_workflow_handle(binding.workflow_id, run_id=binding.run_id)
                )
                initiated = [
                    e
                    for e in events.values()
                    if e.HasField("start_child_workflow_execution_initiated_event_attributes")
                    and e.start_child_workflow_execution_initiated_event_attributes.workflow_id
                    == request.child_workflow_id
                ]
                if len(initiated) != 1:
                    raise _reject()
                init = initiated[0]
                attributes = init.start_child_workflow_execution_initiated_event_attributes
                if (attributes.workflow_type.name, attributes.task_queue.name) != (
                    APPROVAL_WORKFLOW_NAME,
                    TASK_WORKFLOW_TASK_QUEUE,
                ):
                    raise _reject()
                cancelled = [
                    e
                    for e in events.values()
                    if e.HasField("child_workflow_execution_canceled_event_attributes")
                    and e.child_workflow_execution_canceled_event_attributes.initiated_event_id
                    == init.event_id
                ]
                if len(cancelled) != 1 or cancelled[0].event_id <= init.event_id:
                    raise _reject()
                end = cancelled[0]
                if not end.HasField("event_time"):
                    raise _reject()
                identity = end.child_workflow_execution_canceled_event_attributes.workflow_execution
                if (identity.workflow_id, identity.run_id) != (
                    request.child_workflow_id,
                    child_run_id,
                ):
                    raise _reject()
                values = await self.client.data_converter.decode(
                    init.start_child_workflow_execution_initiated_event_attributes.input.payloads,
                    [TaskAgentApprovalWorkflowInput],
                )
                if (
                    len(values) != 1
                    or TaskAgentApprovalWorkflowInput.model_validate(values[0]) != request
                ):
                    raise _reject()
                child = await self.client.get_workflow_handle(
                    request.child_workflow_id, run_id=child_run_id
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
                    request.child_workflow_id,
                    child_run_id,
                    APPROVAL_WORKFLOW_NAME,
                    TASK_WORKFLOW_TASK_QUEUE,
                    WorkflowExecutionStatus.CANCELED,
                ) or (
                    child.raw_description.workflow_execution_info.parent_execution.workflow_id,
                    child.raw_description.workflow_execution_info.parent_execution.run_id,
                ) != (binding.workflow_id, binding.run_id):
                    raise _reject()
                self._activity(binding)
                return end.event_time.ToDatetime(tzinfo=UTC)
        except ModelExecutionProofRejected:
            raise
        except Exception:
            raise _reject() from None
