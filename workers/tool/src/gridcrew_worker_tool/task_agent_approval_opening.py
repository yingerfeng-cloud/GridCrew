"""Prepare real protected approval subjects on the existing Task control queue."""

from gridcrew_application import (
    AuthorizationDenied,
    IdempotencyConflict,
    InvalidMutation,
    ResourceConflict,
    ResourceNotFound,
)
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_contracts.task_agent_approval import (
    TaskAgentApprovalOpenRequest,
    TaskAgentApprovalReference,
)
from gridcrew_persistence.task_agent_approval_opening import (
    SqlTaskAgentApprovalPreparer,
    task_agent_approval_id,
    task_agent_approval_operation_id,
)
from gridcrew_temporal_workflows.task_agent import PREPARE_APPROVAL
from temporalio import activity
from temporalio.exceptions import ApplicationError


class TaskAgentApprovalOpenActivities:
    def __init__(self, preparer: SqlTaskAgentApprovalPreparer) -> None:
        self._preparer = preparer

    @activity.defn(name=PREPARE_APPROVAL)
    async def prepare_approval(
        self, request: TaskAgentApprovalOpenRequest
    ) -> TaskAgentApprovalReference:
        activity.heartbeat(
            {"phase": "agent-approval-prepare", "task_id": str(request.decision.task_id)}
        )
        try:
            result = await self._preparer.prepare(request)
            result = TaskAgentApprovalReference.model_validate(result.model_dump())
            if (result.approval_id, result.operation_id, result.round, result.deadline_at) != (
                task_agent_approval_id(request),
                task_agent_approval_operation_id(request),
                request.round,
                request.deadline_at,
            ):
                raise InvalidMutation(
                    "Approval preparation differs from its original controlled request"
                )
        except AuthorizationDenied:
            raise ApplicationError(
                "Approval preparation is no longer authorized",
                type="GridCrewAuthorizationDenied",
                non_retryable=True,
            ) from None
        except (
            IdempotencyConflict,
            InvalidMutation,
            ResourceConflict,
            ResourceNotFound,
            ModelExecutionProofRejected,
            ValueError,
        ):
            raise ApplicationError(
                "Approval preparation is no longer current or valid",
                type="GridCrewInvalidTaskFact",
                non_retryable=True,
            ) from None
        except Exception:
            raise ApplicationError(
                "Approval preparation is unavailable", type="GridCrewTaskControlUnavailable"
            ) from None
        activity.heartbeat(
            {"phase": "agent-approval-prepared", "task_id": str(request.decision.task_id)}
        )
        return result
