"""Bounded original Task controls for committed M3 deliveries; no model or tool dispatch."""

import asyncio
from contextlib import suppress
from datetime import timedelta

from gridcrew_contracts import (
    CompensateTaskResult,
    InspectTaskArtifactResult,
    MarkTaskCompensationPendingInput,
    PrepareTaskActivityResult,
    RecordTaskResultInput,
    TaskWorkflowInput,
)
from gridcrew_contracts.task_agent import TaskAgentDeliveryRequest
from gridcrew_persistence.task_agent_controls import SqlTaskAgentControlStore
from gridcrew_temporal_workflows.constants import TASK_CONTROL_TASK_QUEUE
from gridcrew_temporal_workflows.task_agent import (
    COMPENSATE,
    COMPENSATION_PENDING,
    DELIVER,
    RECORD_RESULT,
)
from temporalio import activity
from temporalio.exceptions import ApplicationError, CancelledError

from gridcrew_worker_tool.task_activities import _activity_error


def _identity(name: str) -> tuple[str, str, str]:
    if not activity.in_activity():
        raise _context_error()
    info = activity.info()
    compensate = name == COMPENSATE
    attempts, start, schedule, heartbeat = (6, 60, 600, 10) if compensate else (5, 15, 60, 5)
    if (
        info.is_local
        or not info.task_token
        or not 1 <= info.attempt <= attempts
        or info.activity_type != name
        or info.task_queue != TASK_CONTROL_TASK_QUEUE
        or not info.workflow_id
        or not info.workflow_run_id
        or info.heartbeat_timeout is None
        or not timedelta(0) < info.heartbeat_timeout <= timedelta(seconds=heartbeat)
        or info.start_to_close_timeout is None
        or not timedelta(0) < info.start_to_close_timeout <= timedelta(seconds=start)
        or info.schedule_to_close_timeout is None
        or not timedelta(0) < info.schedule_to_close_timeout <= timedelta(seconds=schedule)
        or (
            info.retry_policy is not None
            and not 1 <= info.retry_policy.maximum_attempts <= attempts
        )
        or activity.is_cancelled()
        or activity.is_worker_shutdown()
    ):
        raise _context_error()
    return info.workflow_namespace or info.namespace, info.workflow_id, info.workflow_run_id


def _context_error() -> ApplicationError:
    return ApplicationError(
        "Task control requires its bounded remote original Workflow Activity",
        type="GridCrewInvalidTaskFact",
        non_retryable=True,
    )


async def _heartbeat() -> None:
    while True:
        activity.heartbeat({"phase": "task_agent_control"})
        await asyncio.sleep(2)


class TaskAgentControlActivities:
    def __init__(self, store: SqlTaskAgentControlStore) -> None:
        self._store = store

    @activity.defn(name=RECORD_RESULT)
    async def record_result(self, payload: RecordTaskResultInput) -> PrepareTaskActivityResult:
        namespace, workflow_id, run_id = _identity(RECORD_RESULT)
        pulse = asyncio.create_task(_heartbeat())
        try:
            return await self._store.record_result(
                payload, namespace=namespace, workflow_id=workflow_id, run_id=run_id
            )
        except (asyncio.CancelledError, CancelledError):
            raise
        except Exception as error:
            raise _activity_error(error) from None
        finally:
            pulse.cancel()
            with suppress(asyncio.CancelledError):
                await pulse

    @activity.defn(name=COMPENSATE)
    async def compensate_result(self, request: TaskWorkflowInput) -> CompensateTaskResult:
        namespace, workflow_id, run_id = _identity(COMPENSATE)
        pulse = asyncio.create_task(_heartbeat())
        try:
            return await self._store.compensate_result(
                request,
                namespace=namespace,
                workflow_id=workflow_id,
                run_id=run_id,
                native_activity_id=activity.info().activity_id,
            )
        except (asyncio.CancelledError, CancelledError):
            raise
        except Exception as error:
            raise _activity_error(error) from None
        finally:
            pulse.cancel()
            with suppress(asyncio.CancelledError):
                await pulse

    @activity.defn(name=COMPENSATION_PENDING)
    async def mark_pending(self, payload: MarkTaskCompensationPendingInput) -> None:
        namespace, workflow_id, run_id = _identity(COMPENSATION_PENDING)
        pulse = asyncio.create_task(_heartbeat())
        try:
            await self._store.mark_pending(
                payload.request,
                namespace=namespace,
                workflow_id=workflow_id,
                run_id=run_id,
                native_activity_id=activity.info().activity_id,
            )
        except (asyncio.CancelledError, CancelledError):
            raise
        except Exception as error:
            raise _activity_error(error) from None
        finally:
            pulse.cancel()
            with suppress(asyncio.CancelledError):
                await pulse

    @activity.defn(name=DELIVER)
    async def reject_legacy_delivery(
        self, request: TaskAgentDeliveryRequest
    ) -> InspectTaskArtifactResult:
        raise ApplicationError(
            "Legacy control-queue delivery requires controlled recovery before publication",
            type="GridCrewLegacyDeliveryRecoveryRequired",
            non_retryable=True,
        )
