"""Cross-verify native parent/current histories before mirroring a continued Run."""

from __future__ import annotations

import asyncio
from datetime import timedelta

from gridcrew_application import OpenWorkflowExecution, WorkflowCloseReceipt, WorkflowStartReceipt
from gridcrew_contracts import TaskWorkflowInput
from gridcrew_persistence import SqlTemporalDispatchStore
from gridcrew_temporal_workflows import (
    TASK_REGISTER_RUN_ACTIVITY_NAME,
    TASK_WORKFLOW_NAME,
    TASK_WORKFLOW_TASK_QUEUE,
)
from gridcrew_temporal_workflows.history import verify_continuation_histories
from temporalio import activity
from temporalio.client import Client
from temporalio.exceptions import ApplicationError, CancelledError

from gridcrew_worker_tool.task_activities import _activity_error, _execution_identity


def _registration_error(error: Exception) -> ApplicationError:
    mapped = _activity_error(error)
    if isinstance(error, ApplicationError):
        return ApplicationError(
            mapped.message,
            type=mapped.type,
            non_retryable=error.non_retryable,
            next_retry_delay=error.next_retry_delay,
            category=error.category,
        )
    return mapped


class TaskRunActivities:
    def __init__(self, store: SqlTemporalDispatchStore, client: Client) -> None:
        self._store = store
        self._client = client

    @activity.defn(name=TASK_REGISTER_RUN_ACTIVITY_NAME)
    async def register_continued_run(self, request: TaskWorkflowInput) -> None:
        namespace, workflow_id, run_id = _execution_identity()
        continuation = request.continuation or request.agent_continuation
        if continuation is None or namespace != self._client.namespace:
            raise ApplicationError(
                "Run registration has no native continuation",
                type="GridCrewInvalidTaskFact",
                non_retryable=True,
            )
        try:
            activity.heartbeat({"phase": "verify-continued-run"})
            parent = await self._client.get_workflow_handle(
                workflow_id, run_id=continuation.parent_run_id
            ).fetch_history(rpc_timeout=timedelta(seconds=10))
            current = await self._client.get_workflow_handle(
                workflow_id, run_id=run_id
            ).fetch_history(rpc_timeout=timedelta(seconds=10))
        except (asyncio.CancelledError, CancelledError):
            raise
        except Exception as error:
            raise _registration_error(error) from None
        try:
            verified = await verify_continuation_histories(
                parent,
                current,
                workflow_id=workflow_id,
                parent_run_id=continuation.parent_run_id,
                run_id=run_id,
                tenant_id=request.tenant_id,
                task_id=request.task_id,
            )
            if verified.request != request:
                raise ValueError("Activity continuation is not its native Started payload")
            await self._store.record_continuation(
                OpenWorkflowExecution(
                    tenant_id=request.tenant_id,
                    task_id=request.task_id,
                    namespace=namespace,
                    workflow_id=workflow_id,
                    run_id=continuation.parent_run_id,
                ),
                WorkflowCloseReceipt(
                    close_status="continued_as_new",
                    closed_at=verified.parent_closed_at,
                    close_event_id=verified.parent_close_event_id,
                    continued_run=WorkflowStartReceipt(
                        namespace=namespace,
                        workflow_id=workflow_id,
                        run_id=run_id,
                        workflow_type=TASK_WORKFLOW_NAME,
                        task_queue=TASK_WORKFLOW_TASK_QUEUE,
                        worker_build_id=verified.worker_build_id,
                        started_at=verified.started_at,
                    ),
                    continued_generation=verified.run_generation,
                    first_run_id=verified.first_run_id,
                ),
                request=request,
            )
        except (asyncio.CancelledError, CancelledError):
            raise
        except ValueError:
            raise ApplicationError(
                "Native continuation proof is invalid",
                type="GridCrewInvalidTaskFact",
                non_retryable=True,
            ) from None
        except Exception as error:
            raise _registration_error(error) from None
