"""Temporal parent Task input-wait Activities backed by append-only facts."""

from __future__ import annotations

from gridcrew_contracts import CommandProcessingResult, InputCommandMessage, OpenInputRequestInput
from gridcrew_persistence import SqlInputActivityStore
from gridcrew_temporal_workflows import (
    TASK_ACCEPT_INPUT_ACTIVITY_NAME,
    TASK_OPEN_INPUT_ACTIVITY_NAME,
    TASK_TIMEOUT_INPUT_ACTIVITY_NAME,
)
from temporalio import activity
from temporalio.exceptions import ApplicationError


class InputControlActivities:
    def __init__(self, store: SqlInputActivityStore) -> None:
        self._store = store

    @activity.defn(name=TASK_OPEN_INPUT_ACTIVITY_NAME)
    async def open_input(self, request: OpenInputRequestInput) -> OpenInputRequestInput:
        workflow_id, run_id = _parent_identity()
        activity.heartbeat({"phase": "input-open", "task_id": str(request.task_id)})
        try:
            return await self._store.open(request, workflow_id=workflow_id, run_id=run_id)
        except Exception as error:
            raise _activity_error(error) from error

    @activity.defn(name=TASK_ACCEPT_INPUT_ACTIVITY_NAME)
    async def accept_input(self, message: InputCommandMessage) -> CommandProcessingResult:
        workflow_id, run_id = _parent_identity()
        activity.heartbeat({"phase": "input-accept", "command_id": str(message.command_id)})
        try:
            return await self._store.accept(message, workflow_id=workflow_id, run_id=run_id)
        except Exception as error:
            raise _activity_error(error) from error

    @activity.defn(name=TASK_TIMEOUT_INPUT_ACTIVITY_NAME)
    async def timeout_input(self, request: OpenInputRequestInput) -> OpenInputRequestInput:
        workflow_id, run_id = _parent_identity()
        activity.heartbeat({"phase": "input-timeout", "task_id": str(request.task_id)})
        try:
            return await self._store.timeout(request, workflow_id=workflow_id, run_id=run_id)
        except Exception as error:
            raise _activity_error(error) from error


def _parent_identity() -> tuple[str, str]:
    info = activity.info()
    if info.workflow_id is None or info.workflow_run_id is None:
        raise ApplicationError(
            "Input Activity has no parent Task Workflow identity",
            type="GridCrewInvalidTaskFact",
            non_retryable=True,
        )
    return info.workflow_id, info.workflow_run_id


def _activity_error(error: Exception) -> ApplicationError:
    non_retryable = isinstance(error, ValueError)
    return ApplicationError(
        "Input Activity failed",
        type="GridCrewInvalidTaskFact" if non_retryable else "GridCrewInputStoreUnavailable",
        non_retryable=non_retryable,
    )
