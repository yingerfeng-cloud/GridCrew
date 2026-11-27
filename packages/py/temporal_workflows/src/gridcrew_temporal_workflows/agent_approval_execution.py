"""Verify a human round against its actual child Activity and current parent Task."""

import asyncio
from contextvars import ContextVar
from datetime import UTC, timedelta

from gridcrew_contracts.model_execution import (
    ModelExecutionProofRejected,
    NativeObservationUnavailable,
)
from gridcrew_contracts.task_agent_approval_round import (
    ApprovalRoundPhase,
    TaskAgentApprovalRoundAdmission,
    TaskAgentApprovalWorkflowInput,
    agent_approval_round_checksum,
)
from temporalio import activity
from temporalio.api.enums.v1 import PendingActivityState
from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.common import QueryRejectCondition
from temporalio.exceptions import TemporalError
from temporalio.service import RPCError, RPCStatusCode

from gridcrew_temporal_workflows.constants import (
    APPROVAL_BEGIN_ACTIVITY_NAME,
    APPROVAL_DECIDE_ACTIVITY_NAME,
    APPROVAL_TIMEOUT_ACTIVITY_NAME,
    APPROVAL_WORKFLOW_NAME,
    TASK_CONTROL_TASK_QUEUE,
    TASK_WORKFLOW_NAME,
    TASK_WORKFLOW_TASK_QUEUE,
)

AGENT_APPROVAL_ROUND_QUERY = "task_agent_approval_round_admission_v1"
_VERIFIED: ContextVar[tuple[TaskAgentApprovalWorkflowInput, str, str, int] | None] = ContextVar(
    "verified_native_approval_attempt", default=None
)
_ACTIVITIES: dict[ApprovalRoundPhase, str] = {
    "begin": APPROVAL_BEGIN_ACTIVITY_NAME,
    "decide": APPROVAL_DECIDE_ACTIVITY_NAME,
    "timeout": APPROVAL_TIMEOUT_ACTIVITY_NAME,
}


def verified_approval_owner() -> tuple[TaskAgentApprovalWorkflowInput, str] | None:
    """Expose only the successful native check for the SDK's still-current Activity attempt."""
    record = _VERIFIED.get()
    if record is None or not activity.in_activity():
        return None
    frame, run_id, activity_id, attempt = record
    info = activity.info()
    if (
        info.workflow_namespace,
        info.workflow_id,
        info.workflow_run_id,
        info.activity_id,
        info.attempt,
    ) != (frame.parent.namespace, frame.child_workflow_id, run_id, activity_id, attempt):
        return None
    return frame, run_id


class TemporalTaskAgentApprovalRoundVerifier:
    def __init__(self, client: Client) -> None:
        self.client = client

    async def verify(
        self, request: TaskAgentApprovalWorkflowInput, phase: ApprovalRoundPhase
    ) -> None:
        _VERIFIED.set(None)
        request = TaskAgentApprovalWorkflowInput.model_validate(request.model_dump())
        if phase not in _ACTIVITIES:
            raise ModelExecutionProofRejected("approval.round.phase")
        info = self._activity(request, phase)
        parent = request.parent
        try:
            async with asyncio.timeout(5):
                parent_handle = self.client.get_workflow_handle(
                    parent.workflow_id, run_id=parent.run_id
                )
                state = TaskAgentApprovalRoundAdmission.model_validate(
                    await parent_handle.query(
                        AGENT_APPROVAL_ROUND_QUERY,
                        result_type=TaskAgentApprovalRoundAdmission,
                        reject_condition=QueryRejectCondition.NOT_OPEN,
                        rpc_timeout=timedelta(seconds=2),
                    )
                )
                parent_description = await parent_handle.describe(rpc_timeout=timedelta(seconds=2))
                child_description = await self.client.get_workflow_handle(
                    request.child_workflow_id, run_id=info.workflow_run_id
                ).describe(rpc_timeout=timedelta(seconds=2))
        except RPCError as error:
            if error.status in {
                RPCStatusCode.UNAVAILABLE,
                RPCStatusCode.DEADLINE_EXCEEDED,
                RPCStatusCode.RESOURCE_EXHAUSTED,
            }:
                raise NativeObservationUnavailable("approval.round.native_unavailable") from None
            raise ModelExecutionProofRejected("approval.round.native_unavailable") from None
        except TimeoutError:
            raise NativeObservationUnavailable("approval.round.native_unavailable") from None
        except (TemporalError, ValueError, TypeError):
            raise ModelExecutionProofRejected("approval.round.native_unavailable") from None
        if (
            state.request_checksum != agent_approval_round_checksum(request)
            or state.child_workflow_id != request.child_workflow_id
            or state.workflow_build_id != parent.workflow_build_id
            or state.run_generation != parent.run_generation
            or state.deadline_at != request.deadline_at
            or state.cancel_requested
        ):
            raise ModelExecutionProofRejected("approval.round.parent_frame")
        if (
            parent_description.namespace,
            parent_description.id,
            parent_description.run_id,
            parent_description.workflow_type,
            parent_description.task_queue,
            parent_description.status,
        ) != (
            parent.namespace,
            parent.workflow_id,
            parent.run_id,
            TASK_WORKFLOW_NAME,
            TASK_WORKFLOW_TASK_QUEUE,
            WorkflowExecutionStatus.RUNNING,
        ):
            raise ModelExecutionProofRejected("approval.round.parent_execution")
        if (
            child_description.namespace,
            child_description.id,
            child_description.run_id,
            child_description.workflow_type,
            child_description.task_queue,
            child_description.status,
        ) != (
            parent.namespace,
            request.child_workflow_id,
            info.workflow_run_id,
            APPROVAL_WORKFLOW_NAME,
            TASK_WORKFLOW_TASK_QUEUE,
            WorkflowExecutionStatus.RUNNING,
        ) or (
            child_description.raw_description.workflow_execution_info.parent_execution.workflow_id,
            child_description.raw_description.workflow_execution_info.parent_execution.run_id,
        ) != (parent.workflow_id, parent.run_id):
            raise ModelExecutionProofRejected("approval.round.child_execution")
        children = [
            child
            for child in parent_description.raw_description.pending_children
            if child.workflow_id == request.child_workflow_id
        ]
        if len(children) != 1 or (
            children[0].run_id,
            children[0].workflow_type_name,
        ) != (info.workflow_run_id, APPROVAL_WORKFLOW_NAME):
            raise ModelExecutionProofRejected("approval.round.child_not_pending")
        pending = [
            p
            for p in child_description.raw_description.pending_activities
            if p.activity_id == info.activity_id
        ]
        if (
            len(pending) != 1
            or pending[0].activity_type.name != _ACTIVITIES[phase]
            or pending[0].attempt != info.attempt
            or pending[0].maximum_attempts not in {1, 2, 3, 4, 5}
            or info.attempt > pending[0].maximum_attempts
            or pending[0].paused
            or pending[0].state != PendingActivityState.PENDING_ACTIVITY_STATE_STARTED
        ):
            raise ModelExecutionProofRejected("approval.round.attempt_not_pending")
        # Parent Query clocks do not advance while only a child timer fires. Use
        # actual server Activity timestamps, never a fabricated wall-clock value.
        if phase in {"decide", "timeout"}:
            current = pending[0]
            if not current.HasField("last_started_time") or not current.HasField("scheduled_time"):
                raise ModelExecutionProofRejected("approval.round.time_unavailable")
            scheduled = current.scheduled_time.ToDatetime(tzinfo=UTC)
            started = current.last_started_time.ToDatetime(tzinfo=UTC)
            if (
                started < scheduled
                or (phase == "timeout" and scheduled < request.deadline_at)
                or (phase == "decide" and started >= request.deadline_at)
            ):
                raise ModelExecutionProofRejected("approval.round.deadline")
        verified = self._activity(request, phase)
        if verified.workflow_run_id is not None:
            _VERIFIED.set(
                (request, verified.workflow_run_id, verified.activity_id, verified.attempt)
            )

    def _activity(
        self, request: TaskAgentApprovalWorkflowInput, phase: ApprovalRoundPhase
    ) -> activity.Info:
        if not activity.in_activity():
            raise ModelExecutionProofRejected("approval.round.activity_required")
        info = activity.info()
        if (
            info.is_local
            or not info.task_token
            or info.workflow_type != APPROVAL_WORKFLOW_NAME
            or info.workflow_id != request.child_workflow_id
            or not info.workflow_run_id
            or info.workflow_namespace != request.parent.namespace
            or info.namespace != request.parent.namespace
            or self.client.namespace != request.parent.namespace
            or info.activity_type != _ACTIVITIES[phase]
            or info.task_queue != TASK_CONTROL_TASK_QUEUE
            or info.attempt not in {1, 2, 3, 4, 5}
            or request.parent.workflow_type != TASK_WORKFLOW_NAME
            or request.parent.workflow_task_queue != TASK_WORKFLOW_TASK_QUEUE
            or activity.is_cancelled()
            or activity.is_worker_shutdown()
            or info.start_to_close_timeout is None
            or not timedelta(0) < info.start_to_close_timeout <= timedelta(seconds=15)
            or info.schedule_to_close_timeout is None
            or not timedelta(0) < info.schedule_to_close_timeout <= timedelta(seconds=60)
            or info.heartbeat_timeout is None
            or not timedelta(0) < info.heartbeat_timeout <= timedelta(seconds=5)
            or (
                info.retry_policy is not None
                and info.retry_policy.maximum_attempts not in {1, 2, 3, 4, 5}
            )
        ):
            raise ModelExecutionProofRejected("approval.round.activity_context")
        return info
