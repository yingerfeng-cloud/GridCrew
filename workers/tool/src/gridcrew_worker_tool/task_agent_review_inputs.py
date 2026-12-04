"""Project completed review references on the existing Task control queue."""

from gridcrew_application import (
    AuthorizationDenied,
    IdempotencyConflict,
    InvalidMutation,
    ResourceConflict,
    ResourceNotFound,
)
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_contracts.task_agent_review import TaskAgentReviewRequest
from gridcrew_contracts.task_commands import InputRevisionOutcome
from gridcrew_persistence.task_agent_review_inputs import SqlTaskAgentReviewInputs
from gridcrew_temporal_workflows.task_agent import REVIEW_INPUT
from temporalio import activity
from temporalio.exceptions import ApplicationError


class TaskAgentReviewActivities:
    def __init__(self, inputs: SqlTaskAgentReviewInputs) -> None:
        self.inputs = inputs

    @activity.defn(name=REVIEW_INPUT)
    async def review_input(self, request: TaskAgentReviewRequest) -> InputRevisionOutcome:
        activity.heartbeat({"phase": "agent-review-input", "task_id": str(request.frame.task_id)})
        try:
            result = await self.inputs.open(request)
            return InputRevisionOutcome.model_validate(result.model_dump())
        except AuthorizationDenied:
            raise ApplicationError(
                "Task review is no longer authorized",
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
                "Task review input is no longer current or valid",
                type="GridCrewInvalidTaskFact",
                non_retryable=True,
            ) from None
        except Exception:
            raise ApplicationError(
                "Task review input is unavailable", type="GridCrewTaskControlUnavailable"
            ) from None
