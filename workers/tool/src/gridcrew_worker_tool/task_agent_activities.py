"""M3 Task plan read on the existing control queue; no scheduling or Task state here."""

from gridcrew_application import (
    AuthorizationDenied,
    IdempotencyConflict,
    InvalidMutation,
    ResourceConflict,
    ResourceNotFound,
)
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_contracts.task_agent import TaskAgentDecisionRequest, TaskAgentPlan
from gridcrew_persistence.task_agent_plans import SqlTaskAgentPlanReader
from gridcrew_temporal_workflows.task_agent import LOAD_PLAN
from temporalio import activity
from temporalio.exceptions import ApplicationError


class TaskAgentPlanActivities:
    def __init__(self, reader: SqlTaskAgentPlanReader) -> None:
        self._reader = reader

    @activity.defn(name=LOAD_PLAN)
    async def load_plan(self, request: TaskAgentDecisionRequest) -> TaskAgentPlan:
        activity.heartbeat({"phase": "load-agent-plan", "task_id": str(request.task_id)})
        try:
            result = await self._reader.read(request)
        except AuthorizationDenied:
            raise ApplicationError(
                "Task plan is no longer authorized",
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
                "Task plan is no longer current or valid",
                type="GridCrewInvalidTaskFact",
                non_retryable=True,
            ) from None
        except Exception:
            raise ApplicationError(
                "Task plan read is unavailable",
                type="GridCrewTaskControlUnavailable",
            ) from None
        activity.heartbeat({"phase": "agent-plan-verified", "task_id": str(request.task_id)})
        return result
