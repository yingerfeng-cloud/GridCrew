"""Bounded original control queue adapter for preassigned human escalation."""

import asyncio
from contextlib import suppress

from gridcrew_application import (
    AuthorizationDenied,
    IdempotencyConflict,
    InvalidMutation,
    ResourceConflict,
    ResourceNotFound,
)
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_contracts.task_agent_approval import TaskAgentApprovalReference
from gridcrew_contracts.task_agent_escalation import TaskAgentEscalationRequest
from gridcrew_persistence.task_agent_approval_escalation import SqlTaskAgentApprovalEscalation
from gridcrew_temporal_workflows.task_agent import ESCALATE_APPROVAL
from temporalio import activity
from temporalio.exceptions import ApplicationError

from gridcrew_worker_tool.task_agent_controls import _heartbeat


class TaskAgentApprovalEscalationActivities:
    def __init__(self, escalation: SqlTaskAgentApprovalEscalation) -> None:
        self.escalation = escalation

    @activity.defn(name=ESCALATE_APPROVAL)
    async def prepare_escalation(
        self, request: TaskAgentEscalationRequest
    ) -> TaskAgentApprovalReference:
        pulse = asyncio.create_task(_heartbeat())
        try:
            result = await self.escalation.prepare(request)
            return TaskAgentApprovalReference.model_validate(result.model_dump())
        except AuthorizationDenied:
            raise ApplicationError(
                "Approval escalation is no longer authorized",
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
                "Approval escalation sources are no longer current or valid",
                type="GridCrewInvalidTaskFact",
                non_retryable=True,
            ) from None
        except Exception:
            raise ApplicationError(
                "Approval escalation preparation is unavailable",
                type="GridCrewTaskControlUnavailable",
            ) from None
        finally:
            pulse.cancel()
            with suppress(asyncio.CancelledError):
                await pulse
