"""Current control Activity and exact first timeout required before preparing escalation."""

import asyncio
from datetime import UTC, datetime, timedelta

from gridcrew_contracts.model_execution import ModelExecutionBinding, ModelExecutionProofRejected
from gridcrew_contracts.task_agent import TaskAgentPlanAdmission
from gridcrew_contracts.task_agent_escalation import (
    TaskAgentEscalationRequest,
    task_agent_escalation_checksum,
)
from temporalio import activity
from temporalio.api.enums.v1 import PendingActivityState
from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.common import QueryRejectCondition

from gridcrew_temporal_workflows.approval_cancellation import _history
from gridcrew_temporal_workflows.approval_escalation_history import verify_escalation_history
from gridcrew_temporal_workflows.constants import (
    TASK_CONTROL_TASK_QUEUE,
    TASK_WORKFLOW_NAME,
    TASK_WORKFLOW_TASK_QUEUE,
)
from gridcrew_temporal_workflows.task_agent import ESCALATE_APPROVAL, ESCALATION_ADMISSION_QUERY


def _reject() -> ModelExecutionProofRejected:
    return ModelExecutionProofRejected("approval.escalation.native_proof")


class TemporalApprovalEscalationVerifier:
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
            or info.activity_type != ESCALATE_APPROVAL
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

    async def verify(
        self, binding: ModelExecutionBinding, request: TaskAgentEscalationRequest
    ) -> None:
        request = TaskAgentEscalationRequest.model_validate(request.model_dump())
        if request.source.parent != binding or datetime.now(UTC) >= request.control_deadline:
            raise _reject()
        info = self._activity(binding)
        try:
            async with asyncio.timeout(5):
                parent = self.client.get_workflow_handle(binding.workflow_id, run_id=binding.run_id)
                state = TaskAgentPlanAdmission.model_validate(
                    await parent.query(
                        ESCALATION_ADMISSION_QUERY,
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
                    task_agent_escalation_checksum(request),
                    info.activity_id,
                    binding.workflow_build_id,
                    binding.run_generation,
                    request.control_deadline,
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
                    or pending[0].activity_type.name != ESCALATE_APPROVAL
                    or pending[0].attempt != info.attempt
                    or pending[0].maximum_attempts not in {1, 2, 3}
                    or info.attempt > pending[0].maximum_attempts
                    or pending[0].paused
                    or pending[0].state != PendingActivityState.PENDING_ACTIVITY_STATE_STARTED
                ):
                    raise _reject()
                events = await _history(parent)
                selected = [
                    e
                    for e in events.values()
                    if e.HasField("activity_task_scheduled_event_attributes")
                    and e.activity_task_scheduled_event_attributes.activity_id == info.activity_id
                ]
                if len(selected) != 1:
                    raise _reject()
                inputs = await self.client.data_converter.decode(
                    selected[0].activity_task_scheduled_event_attributes.input.payloads,
                    [TaskAgentEscalationRequest],
                )
                if (
                    len(inputs) != 1
                    or TaskAgentEscalationRequest.model_validate(inputs[0]) != request
                ):
                    raise _reject()
                await verify_escalation_history(
                    self.client,
                    binding,
                    events,
                    request.origin(),
                    selected_event=selected[0],
                    deadline_at=request.deadline_at,
                )
                self._activity(binding)
                if datetime.now(UTC) >= request.control_deadline:
                    raise _reject()
        except ModelExecutionProofRejected:
            raise
        except Exception:
            raise _reject() from None
