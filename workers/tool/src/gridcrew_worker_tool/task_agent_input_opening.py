"""Open verified missing-input facts on the existing Task control queue."""

from gridcrew_application import (
    AuthorizationDenied,
    IdempotencyConflict,
    InvalidMutation,
    ResourceConflict,
    ResourceNotFound,
)
from gridcrew_contracts import OpenInputRequestInput
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_contracts.task_agent_input_opening import TaskAgentInputOpenRequest
from gridcrew_persistence.task_agent_input_opening import SqlTaskAgentInputOpener
from gridcrew_temporal_workflows.task_agent import OPEN_INPUT
from temporalio import activity
from temporalio.exceptions import ApplicationError


class TaskAgentInputOpenActivities:
    def __init__(self, opener: SqlTaskAgentInputOpener) -> None:
        self._opener = opener

    @activity.defn(name=OPEN_INPUT)
    async def open_input(self, request: TaskAgentInputOpenRequest) -> OpenInputRequestInput:
        activity.heartbeat({"phase": "agent-input-open", "task_id": str(request.decision.task_id)})
        try:
            result = await self._opener.open(request)
            result = OpenInputRequestInput.model_validate(result.model_dump())
            if result != request.opened_input():
                raise InvalidMutation("Opened input differs from its original Task request")
        except AuthorizationDenied:
            raise ApplicationError(
                "Task input opening is no longer authorized",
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
                "Task input opening is no longer current or valid",
                type="GridCrewInvalidTaskFact",
                non_retryable=True,
            ) from None
        except Exception:
            raise ApplicationError(
                "Task input opening is unavailable",
                type="GridCrewTaskControlUnavailable",
            ) from None
        activity.heartbeat({"phase": "agent-input-opened", "task_id": str(result.task_id)})
        return result
