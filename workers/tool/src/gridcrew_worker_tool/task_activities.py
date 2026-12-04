"""Control-plane Activities for the existing Task kernel and qualified preparation."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from gridcrew_contracts import (
    CompensateTaskResult,
    MarkTaskCompensationPendingInput,
    PrepareTaskActivityResult,
    RecordTaskResultInput,
    TaskWorkflowInput,
)
from gridcrew_contracts.task_agent import TaskAgentBootstrap
from gridcrew_contracts.task_agent_checkpoint import TaskAgentCheckpointRequest
from gridcrew_contracts.task_agent_continuation import TaskAgentContinuation
from gridcrew_contracts.task_agent_resume import TaskAgentResumeRequest
from gridcrew_persistence import SqlTaskActivityStore, SqlTaskCompensationStore
from gridcrew_persistence.task_agent_checkpoints import SqlTaskAgentCheckpointReader
from gridcrew_persistence.task_agent_preparation import SqlTaskAgentPreparer
from gridcrew_temporal_workflows import (
    TASK_COMPENSATE_ACTIVITY_NAME,
    TASK_COMPENSATION_PENDING_ACTIVITY_NAME,
    TASK_PREPARE_ACTIVITY_NAME,
    TASK_RECORD_RESULT_ACTIVITY_NAME,
)
from gridcrew_temporal_workflows.task_agent import CHECKPOINT, RESTORE, RESUME_INPUT
from temporalio import activity
from temporalio.exceptions import ApplicationError, CancelledError

if TYPE_CHECKING:
    from gridcrew_worker_tool.task_agent_controls import TaskAgentControlActivities


class TaskControlActivities:
    def __init__(
        self,
        store: SqlTaskActivityStore,
        compensation: SqlTaskCompensationStore,
        *,
        agent: TaskAgentControlActivities | None = None,
        agent_preparer: SqlTaskAgentPreparer | None = None,
        agent_checkpoints: SqlTaskAgentCheckpointReader | None = None,
    ) -> None:
        self._store = store
        self._compensation = compensation
        self.agent = agent
        self._agent_preparer = agent_preparer
        self._agent_checkpoints = agent_checkpoints

    @activity.defn(name=CHECKPOINT)
    async def checkpoint_agent(self, request: TaskAgentCheckpointRequest) -> TaskAgentContinuation:
        _execution_identity()
        activity.heartbeat({"phase": "checkpoint-agent"})
        try:
            if self._agent_checkpoints is None:
                raise ApplicationError(
                    "Native checkpoint reader is not configured",
                    type="GridCrewInvalidTaskFact",
                    non_retryable=True,
                )
            return await self._agent_checkpoints.read(request)
        except ApplicationError:
            raise
        except Exception as error:
            raise _activity_error(error) from None

    @activity.defn(name=RESTORE)
    async def restore_agent(self, request: TaskWorkflowInput) -> PrepareTaskActivityResult:
        namespace, workflow_id, run_id = _execution_identity()
        activity.heartbeat({"phase": "restore-agent"})
        try:
            if self._agent_preparer is None:
                raise ApplicationError(
                    "Native restoration is not configured",
                    type="GridCrewInvalidTaskFact",
                    non_retryable=True,
                )
            return await self._agent_preparer.prepare_continued(
                request, namespace=namespace, workflow_id=workflow_id, run_id=run_id
            )
        except ApplicationError:
            raise
        except Exception as error:
            raise _activity_error(error) from None

    @activity.defn(name=RESUME_INPUT)
    async def resume_agent_input(self, request: TaskAgentResumeRequest) -> TaskAgentBootstrap:
        namespace, workflow_id, run_id = _execution_identity()
        activity.heartbeat({"phase": "resume-agent-input", "task_id": str(request.request.task_id)})
        try:
            if self._agent_preparer is None:
                raise ApplicationError(
                    "Revision preparation is not configured",
                    type="GridCrewInvalidTaskFact",
                    non_retryable=True,
                )
            return await self._agent_preparer.prepare_revision(
                request, namespace=namespace, workflow_id=workflow_id, run_id=run_id
            )
        except ApplicationError:
            raise
        except Exception as error:
            raise _activity_error(error) from None

    @activity.defn(name=TASK_PREPARE_ACTIVITY_NAME)
    async def prepare_task(self, request: TaskWorkflowInput) -> PrepareTaskActivityResult:
        namespace, workflow_id, run_id = _execution_identity()
        activity.heartbeat({"phase": "validate-task", "task_id": str(request.task_id)})
        try:
            return await self._store.prepare_task(
                request,
                namespace=namespace,
                workflow_id=workflow_id,
                run_id=run_id,
            )
        except ApplicationError:
            raise
        except Exception as error:
            raise _activity_error(error) from None

    @activity.defn(name=TASK_RECORD_RESULT_ACTIVITY_NAME)
    async def record_result(self, request: RecordTaskResultInput) -> PrepareTaskActivityResult:
        namespace, workflow_id, run_id = _execution_identity()
        activity.heartbeat({"phase": "record-result", "task_id": str(request.request.task_id)})
        try:
            return await self._store.record_result(
                request,
                namespace=namespace,
                workflow_id=workflow_id,
                run_id=run_id,
            )
        except ApplicationError:
            raise
        except Exception as error:
            raise _activity_error(error) from error

    @activity.defn(name=TASK_COMPENSATE_ACTIVITY_NAME)
    async def compensate_result(self, request: TaskWorkflowInput) -> CompensateTaskResult:
        namespace, workflow_id, run_id = _execution_identity()
        try:
            activity.heartbeat({"phase": "compensate-result", "task_id": str(request.task_id)})
            return await self._compensation.compensate_inspection(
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

    @activity.defn(name=TASK_COMPENSATION_PENDING_ACTIVITY_NAME)
    async def mark_compensation_pending(self, request: MarkTaskCompensationPendingInput) -> None:
        namespace, workflow_id, run_id = _execution_identity()
        try:
            activity.heartbeat(
                {"phase": "compensation-pending", "task_id": str(request.request.task_id)}
            )
            await self._compensation.mark_pending(
                request.request,
                namespace=namespace,
                workflow_id=workflow_id,
                run_id=run_id,
                native_activity_id=activity.info().activity_id,
            )
        except (asyncio.CancelledError, CancelledError):
            raise
        except Exception as error:
            raise _activity_error(error) from None


def _execution_identity() -> tuple[str, str, str]:
    info = activity.info()
    if info.workflow_id is None or info.workflow_run_id is None:
        raise ApplicationError(
            "Activity has no Workflow identity",
            type="GridCrewInvalidTaskFact",
            non_retryable=True,
        )
    return info.workflow_namespace or info.namespace, info.workflow_id, info.workflow_run_id


def _activity_error(error: Exception) -> ApplicationError:
    error_type = type(error).__name__
    non_retryable = error_type in {
        "InvalidMutation",
        "ResourceConflict",
        "ResourceNotFound",
        "IdempotencyConflict",
        "AuthorizationDenied",
        "ValidationError",
        "ModelExecutionProofRejected",
    }
    return ApplicationError(
        "Task control Activity failed",
        type="GridCrewAuthorizationDenied"
        if error_type == "AuthorizationDenied"
        else "GridCrewInvalidTaskFact"
        if non_retryable
        else "GridCrewTaskControlUnavailable",
        non_retryable=non_retryable,
    )
