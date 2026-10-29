"""Bounded remote SDK Activity; no model text, Task transitions or adapter retries."""

import asyncio
from contextlib import suppress
from datetime import timedelta

from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_application.platform import PlatformApplicationError
from gridcrew_application.task_document_tools import DocumentToolDispatchPending
from gridcrew_application.task_file_tools import FileToolDispatchPending
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_contracts.task_agent import TaskAgentReceipt, TaskAgentStepRequest
from gridcrew_observability import get_logger
from gridcrew_temporal_workflows.constants import TASK_TOOL_TASK_QUEUE
from gridcrew_temporal_workflows.task_agent import EXECUTE_STEP
from gridcrew_tool_gateway.document_connector import ConnectorReadError
from gridcrew_tool_gateway.document_publications import PublicationOutcomeUnknown
from temporalio import activity
from temporalio.exceptions import ApplicationError

from gridcrew_worker_tool.capability_execution import TaskCapabilityExecutor

logger = get_logger(__name__)


class TaskCapabilityActivities:
    def __init__(self, executor: TaskCapabilityExecutor) -> None:
        self._executor = executor

    @activity.defn(name=EXECUTE_STEP)
    async def reject_legacy_step(self, request: TaskAgentStepRequest) -> TaskAgentReceipt:
        # A prior uncompleted control-queue step must not start external I/O in control slots.
        raise ApplicationError(
            "Historical capability queue requires controlled Task recovery",
            type="GridCrewLegacyCapabilityRecoveryRequired",
            non_retryable=True,
        )

    @activity.defn(name=EXECUTE_STEP)
    async def execute_step(self, request: TaskAgentStepRequest) -> TaskAgentReceipt:
        if not activity.in_activity():
            raise ApplicationError(
                "Capability execution requires its native Activity",
                type="GridCrewCapabilityContext",
                non_retryable=True,
            )
        info = activity.info()
        if (
            info.is_local
            or info.attempt not in {1, 2, 3}
            or not info.task_token
            or info.activity_type != EXECUTE_STEP
            or info.task_queue != TASK_TOOL_TASK_QUEUE
            or info.heartbeat_timeout is None
            or not timedelta(0) < info.heartbeat_timeout <= timedelta(seconds=10)
            or info.start_to_close_timeout is None
            or not timedelta(0) < info.start_to_close_timeout <= timedelta(seconds=60)
            or info.schedule_to_close_timeout is None
            or not timedelta(0) < info.schedule_to_close_timeout <= timedelta(seconds=180)
            or (
                info.retry_policy is not None
                and info.retry_policy.maximum_attempts not in {1, 2, 3}
            )
            or activity.is_cancelled()
            or activity.is_worker_shutdown()
        ):
            raise ApplicationError(
                "Capability execution requires a bounded remote tool Activity",
                type="GridCrewCapabilityContext",
                non_retryable=True,
            )

        async def heartbeat() -> None:
            while True:
                activity.heartbeat({"phase": "governed_capability", "attempt": info.attempt})
                await asyncio.sleep(2)

        pulse = asyncio.create_task(heartbeat())
        try:
            return await self._executor.execute(request)
        except asyncio.CancelledError:
            raise
        except (
            FileToolDispatchPending,
            DocumentToolDispatchPending,
            ConnectorReadError,
            PublicationOutcomeUnknown,
        ):
            raise ApplicationError(
                "Tool outcome requires its persisted facts to be resolved",
                type="GridCrewToolOutcomeUnresolved",
                non_retryable=True,
            ) from None
        except AuthorizationDenied:
            raise ApplicationError(
                "Capability is no longer authorized",
                type="GridCrewAuthorizationDenied",
                non_retryable=True,
            ) from None
        except (InvalidMutation, ModelExecutionProofRejected, ValueError, TimeoutError) as error:
            logger.warning("capability_step_rejected", error_type=type(error).__name__)
            raise ApplicationError(
                "Capability context, facts or limits rejected the step",
                type="GridCrewInvalidTaskFact",
                non_retryable=True,
            ) from None
        except PlatformApplicationError as error:
            raise ApplicationError(
                "Capability dependency rejected the step",
                type="GridCrewCapabilityDependency",
                non_retryable=400 <= error.status_code < 500,
            ) from None
        except Exception:
            raise ApplicationError(
                "Capability dependency did not complete; inspect persisted facts",
                type="GridCrewCapabilityDependency",
            ) from None
        finally:
            pulse.cancel()
            with suppress(asyncio.CancelledError):
                await pulse
