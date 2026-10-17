"""Temporal child approval Activities backed by durable facts."""

from __future__ import annotations

from gridcrew_application.platform import PlatformApplicationError
from gridcrew_contracts import (
    ApprovalCommandMessage,
    ApprovalWorkflowOutcome,
    CommandProcessingResult,
)
from gridcrew_contracts.task_agent_approval_round import HumanApprovalInput
from gridcrew_persistence import SqlApprovalActivityStore
from gridcrew_temporal_workflows import (
    APPROVAL_BEGIN_ACTIVITY_NAME,
    APPROVAL_DECIDE_ACTIVITY_NAME,
    APPROVAL_TIMEOUT_ACTIVITY_NAME,
)
from temporalio import activity
from temporalio.exceptions import ApplicationError


class ApprovalControlActivities:
    def __init__(self, store: SqlApprovalActivityStore) -> None:
        self._store = store

    @activity.defn(name=APPROVAL_BEGIN_ACTIVITY_NAME)
    async def begin_approval(self, request: HumanApprovalInput) -> HumanApprovalInput:
        workflow_id, run_id = _child_identity()
        activity.heartbeat({"phase": "approval-begin", "approval_id": str(request.approval_id)})
        try:
            return await self._store.begin(request, workflow_id=workflow_id, run_id=run_id)
        except Exception as error:
            raise _activity_error(error) from None

    @activity.defn(name=APPROVAL_DECIDE_ACTIVITY_NAME)
    async def decide_approval(self, message: ApprovalCommandMessage) -> CommandProcessingResult:
        workflow_id, run_id = _child_identity()
        activity.heartbeat({"phase": "approval-decide", "command_id": str(message.command_id)})
        try:
            return await self._store.decide(message, workflow_id=workflow_id, run_id=run_id)
        except Exception as error:
            raise _activity_error(error) from None

    @activity.defn(name=APPROVAL_TIMEOUT_ACTIVITY_NAME)
    async def timeout_approval(self, request: HumanApprovalInput) -> ApprovalWorkflowOutcome:
        workflow_id, run_id = _child_identity()
        activity.heartbeat({"phase": "approval-timeout", "approval_id": str(request.approval_id)})
        try:
            return await self._store.timeout(request, workflow_id=workflow_id, run_id=run_id)
        except Exception as error:
            raise _activity_error(error) from None


def _child_identity() -> tuple[str, str]:
    info = activity.info()
    if info.workflow_id is None or info.workflow_run_id is None:
        raise ApplicationError(
            "Approval Activity has no child Workflow identity",
            type="GridCrewInvalidTaskFact",
            non_retryable=True,
        )
    return info.workflow_id, info.workflow_run_id


def _activity_error(error: Exception) -> ApplicationError:
    non_retryable = isinstance(error, (ValueError, PlatformApplicationError))
    return ApplicationError(
        "Approval Activity failed",
        type="GridCrewInvalidTaskFact" if non_retryable else "GridCrewApprovalStoreUnavailable",
        non_retryable=non_retryable,
    )
