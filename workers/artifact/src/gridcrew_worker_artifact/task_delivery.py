"""Bounded remote final-delivery Activity; publication never changes Task lifecycle."""

import asyncio
from contextlib import suppress
from datetime import timedelta

from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_application.platform import PlatformApplicationError
from gridcrew_contracts import InspectTaskArtifactResult
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_contracts.task_agent import TaskAgentDeliveryRequest
from gridcrew_model_gateway.read_derivation_scope import activity_read_derivations
from gridcrew_persistence.task_agent_delivery_publication import SqlTaskAgentDeliveryPublisher
from gridcrew_temporal_workflows.constants import TASK_ARTIFACT_TASK_QUEUE
from gridcrew_temporal_workflows.task_agent import DELIVER
from temporalio import activity
from temporalio.exceptions import ApplicationError


class TaskAgentDeliveryActivities:
    def __init__(self, publisher: SqlTaskAgentDeliveryPublisher) -> None:
        self._publisher = publisher

    @activity.defn(name=DELIVER)
    async def deliver(self, request: TaskAgentDeliveryRequest) -> InspectTaskArtifactResult:
        if not activity.in_activity():
            raise _context_error()
        info = activity.info()
        if (
            info.is_local
            or not info.task_token
            or info.attempt not in {1, 2, 3, 4}
            or info.activity_type != DELIVER
            or info.task_queue != TASK_ARTIFACT_TASK_QUEUE
            or not info.workflow_id
            or not info.workflow_run_id
            or info.heartbeat_timeout is None
            or not timedelta(0) < info.heartbeat_timeout <= timedelta(seconds=10)
            or info.start_to_close_timeout is None
            or not timedelta(0) < info.start_to_close_timeout <= timedelta(seconds=60)
            or info.schedule_to_close_timeout is None
            or not timedelta(0) < info.schedule_to_close_timeout <= timedelta(seconds=300)
            or (
                info.retry_policy is not None
                and info.retry_policy.maximum_attempts not in {1, 2, 3, 4}
            )
            or activity.is_cancelled()
            or activity.is_worker_shutdown()
        ):
            raise _context_error()

        async def heartbeat() -> None:
            while True:
                activity.heartbeat({"phase": "task_agent_delivery", "attempt": info.attempt})
                await asyncio.sleep(2)

        pulse = asyncio.create_task(heartbeat())
        try:
            with activity_read_derivations():
                return await self._publisher.deliver(request)
        except asyncio.CancelledError:
            raise
        except AuthorizationDenied:
            raise ApplicationError(
                "Task delivery is no longer authorized",
                type="GridCrewAuthorizationDenied",
                non_retryable=True,
            ) from None
        except (InvalidMutation, ModelExecutionProofRejected, ValueError, TimeoutError):
            raise ApplicationError(
                "Task delivery source, facts or limits were rejected",
                type="GridCrewInvalidTaskFact",
                non_retryable=True,
            ) from None
        except PlatformApplicationError as error:
            raise ApplicationError(
                "Task delivery dependency rejected publication",
                type="GridCrewTaskDeliveryUnavailable",
                non_retryable=400 <= error.status_code < 500,
            ) from None
        except Exception:
            raise ApplicationError(
                "Task delivery dependency did not complete; inspect persisted facts",
                type="GridCrewTaskDeliveryUnavailable",
            ) from None
        finally:
            pulse.cancel()
            with suppress(asyncio.CancelledError):
                await pulse


def _context_error() -> ApplicationError:
    return ApplicationError(
        "Task delivery requires its bounded remote Artifact Activity",
        type="GridCrewInvalidTaskFact",
        non_retryable=True,
    )
