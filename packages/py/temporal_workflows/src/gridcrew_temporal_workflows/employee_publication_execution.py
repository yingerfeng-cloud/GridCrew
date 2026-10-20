"""Actual native start, memo and Activity scheduling verification for publication."""

from datetime import timedelta

from gridcrew_contracts.employee_publications import (
    PUBLICATION_COMMIT,
    PUBLICATION_QUEUE,
    PUBLICATION_WORKFLOW,
    PUBLICATION_WORKFLOW_QUEUE,
    PublicationWorkflowReference,
    publication_workflow_id,
)
from temporalio.api.enums.v1 import EventType
from temporalio.client import Client, WorkflowExecutionStatus


def publication_memo(reference: PublicationWorkflowReference) -> dict[str, str]:
    return {
        "gridcrew_tenant_id": str(reference.tenant_id),
        "gridcrew_publication_operation_id": str(reference.operation_id),
        "gridcrew_publication_request_checksum": reference.request_checksum,
        "gridcrew_command_id": str(reference.command_id),
    }


class TemporalPublicationWorkflowVerifier:
    def __init__(self, client: Client) -> None:
        self.client = client

    async def verify(
        self,
        reference: PublicationWorkflowReference,
        *,
        run_id: str | None = None,
        first_run_id: str | None = None,
        activity_id: str | None = None,
    ) -> str:
        identity = publication_workflow_id(reference.tenant_id, reference.operation_id)
        handle = self.client.get_workflow_handle(identity, run_id=run_id)
        description = await handle.describe(rpc_timeout=timedelta(seconds=10))
        if (
            description.id != identity
            or description.namespace != self.client.namespace
            or (run_id is not None and description.run_id != run_id)
            or description.workflow_type != PUBLICATION_WORKFLOW
            or description.task_queue != PUBLICATION_WORKFLOW_QUEUE
            or await description.memo() != publication_memo(reference)
            or description.history_length > 4096
            or (activity_id is not None and description.status != WorkflowExecutionStatus.RUNNING)
        ):
            raise ValueError("Native publication differs from its original source")
        exact = self.client.get_workflow_handle(identity, run_id=description.run_id)
        history = await exact.fetch_history(rpc_timeout=timedelta(seconds=10))
        if (
            not 1 <= len(history.events) <= 4096
            or sum(e.ByteSize() for e in history.events) > 4194304
            or history.events[0].event_type != EventType.EVENT_TYPE_WORKFLOW_EXECUTION_STARTED
        ):
            raise ValueError("Native publication history is incomplete or outside its bound")
        start = history.events[0].workflow_execution_started_event_attributes
        if (
            start.workflow_type.name != PUBLICATION_WORKFLOW
            or start.task_queue.name != PUBLICATION_WORKFLOW_QUEUE
            or (start.workflow_id and start.workflow_id != identity)
            or start.parent_workflow_execution.workflow_id
            or start.attempt != 1
            or len(start.input.payloads) != 1
        ):
            raise ValueError("Publication must be the original standalone technical workflow")
        if await self.client.data_converter.decode(
            start.input.payloads, [PublicationWorkflowReference]
        ) != [reference]:
            raise ValueError("Native publication start has another original operation")
        first = start.first_execution_run_id or description.run_id
        if first_run_id is not None and first != first_run_id:
            raise ValueError("Publication start belongs to another native chain")
        if activity_id is not None:
            scheduled = [
                e.activity_task_scheduled_event_attributes
                for e in history.events
                if e.event_type == EventType.EVENT_TYPE_ACTIVITY_TASK_SCHEDULED
                and e.activity_task_scheduled_event_attributes.activity_id == activity_id
            ]
            if activity_id != "verify-and-publish" or len(scheduled) != 1:
                raise ValueError("Publication Activity has no original scheduling event")
            event = scheduled[0]
            if (
                event.activity_type.name != PUBLICATION_COMMIT
                or event.task_queue.name != PUBLICATION_QUEUE
                or event.start_to_close_timeout.ToTimedelta() != timedelta(seconds=10800)
                or event.schedule_to_close_timeout.ToTimedelta() != timedelta(seconds=32800)
                or event.heartbeat_timeout.ToTimedelta() != timedelta(seconds=30)
                or event.retry_policy.maximum_attempts != 3
                or len(event.input.payloads) != 1
                or await self.client.data_converter.decode(
                    event.input.payloads, [PublicationWorkflowReference]
                )
                != [reference]
            ):
                raise ValueError("Publication Activity has another input or execution policy")
        return first
