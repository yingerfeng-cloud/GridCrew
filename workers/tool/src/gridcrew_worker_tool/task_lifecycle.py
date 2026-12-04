"""Trusted native Temporal cancellation transport and fixed recovery Activities."""

from __future__ import annotations

from datetime import timedelta

from gridcrew_contracts import (
    AuthorizeTaskLifecycleCommandInput,
    CommandProcessingResult,
    CompleteTaskRecoveryCommandInput,
    TaskLifecycleCommandMessage,
)
from gridcrew_persistence import SqlTaskLifecycleStore
from gridcrew_temporal_workflows import (
    TASK_CANCEL_ACTIVITY_NAME,
    TASK_RECOVERY_ACCEPT_ACTIVITY_NAME,
    TASK_RECOVERY_COMPLETE_ACTIVITY_NAME,
)
from temporalio import activity
from temporalio.api.common.v1 import WorkflowExecution
from temporalio.api.enums.v1 import EventType
from temporalio.api.workflowservice.v1 import RequestCancelWorkflowExecutionRequest
from temporalio.client import Client

from gridcrew_worker_tool.task_activities import _activity_error, _execution_identity


def cancel_command_reason(message: TaskLifecycleCommandMessage) -> str:
    return f"gridcrew-command:{message.command_id}"


async def native_cancel_event_id(
    client: Client,
    message: TaskLifecycleCommandMessage,
    workflow_id: str,
    run_id: str,
) -> int | None:
    # Exact-Run History is the proof. RPC completion alone is not task closure.
    history = await client.get_workflow_handle(workflow_id, run_id=run_id).fetch_history(
        rpc_timeout=timedelta(seconds=10)
    )
    for event in history.events:
        if event.event_type == EventType.Value("EVENT_TYPE_WORKFLOW_EXECUTION_CANCEL_REQUESTED"):
            if event.workflow_execution_cancel_requested_event_attributes.identity == (
                cancel_command_reason(message)
            ):
                return event.event_id
    return None


class TaskLifecycleActivities:
    def __init__(self, store: SqlTaskLifecycleStore, client: Client) -> None:
        self._store, self._client = store, client

    @activity.defn(name=TASK_CANCEL_ACTIVITY_NAME)
    async def request_cancel(self, message: TaskLifecycleCommandMessage) -> CommandProcessingResult:
        namespace, workflow_id, run_id = _execution_identity()
        activity.heartbeat({"phase": "verify-cancel-command"})
        try:
            if message.command_type != "cancel" or self._client.namespace != namespace:
                raise ValueError("invalid native cancellation command")
            event_id = await native_cancel_event_id(self._client, message, workflow_id, run_id)
            if event_id is None:
                accepted = await self._store.accept(
                    message, namespace=namespace, workflow_id=workflow_id, run_id=run_id
                )
                if accepted.phase != "accepted":
                    return accepted
                await self._client.workflow_service.request_cancel_workflow_execution(
                    RequestCancelWorkflowExecutionRequest(
                        namespace=namespace,
                        workflow_execution=WorkflowExecution(
                            workflow_id=workflow_id, run_id=run_id
                        ),
                        request_id=str(message.command_id),
                        identity=cancel_command_reason(message),
                        reason=cancel_command_reason(message),
                    ),
                    retry=True,
                    timeout=timedelta(seconds=10),
                )
                event_id = await native_cancel_event_id(self._client, message, workflow_id, run_id)
                if event_id is None:
                    raise OSError("native cancellation reply has no matching History receipt")
            return await self._store.finish_cancel(
                message,
                namespace=namespace,
                workflow_id=workflow_id,
                run_id=run_id,
                cancel_event_id=event_id,
            )
        except Exception as error:
            raise _activity_error(error) from error

    @activity.defn(name=TASK_RECOVERY_ACCEPT_ACTIVITY_NAME)
    async def accept_recovery(
        self,
        request: AuthorizeTaskLifecycleCommandInput,
    ) -> CommandProcessingResult:
        namespace, workflow_id, run_id = _execution_identity()
        try:
            return await self._store.accept(
                request.message,
                namespace=namespace,
                workflow_id=workflow_id,
                run_id=run_id,
                compensation_pending=request.compensation_pending,
            )
        except Exception as error:
            raise _activity_error(error) from error

    @activity.defn(name=TASK_RECOVERY_COMPLETE_ACTIVITY_NAME)
    async def complete_recovery(
        self,
        request: CompleteTaskRecoveryCommandInput,
    ) -> CommandProcessingResult:
        namespace, workflow_id, run_id = _execution_identity()
        try:
            return await self._store.finish_recovery(
                request,
                namespace=namespace,
                workflow_id=workflow_id,
                run_id=run_id,
            )
        except Exception as error:
            raise _activity_error(error) from error
