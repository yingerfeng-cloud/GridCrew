"""Verify exact native evaluation starts and Activity scheduling before source access."""

from datetime import timedelta

from gridcrew_contracts.evaluation_workflow import (
    EVALUATION_CLOSE,
    EVALUATION_OBSERVE,
    EVALUATION_QUEUE,
    EVALUATION_SAVE,
    EVALUATION_WORKFLOW,
    EVALUATION_WORKFLOW_QUEUE,
    LEGACY_SCORE_ATTEMPT_SECONDS,
    SCORE_ATTEMPT_SECONDS,
    SCORE_SCHEDULE_SECONDS,
    EvaluationWorkflowClosing,
    EvaluationWorkflowReference,
    evaluation_workflow_id,
)
from temporalio.api.enums.v1 import EventType
from temporalio.client import Client, WorkflowExecutionStatus


def evaluation_memo(reference: EvaluationWorkflowReference) -> dict[str, str]:
    return {
        "gridcrew_tenant_id": str(reference.tenant_id),
        "gridcrew_evaluation_run_id": str(reference.run_id),
        "gridcrew_evaluation_checksum": reference.run_checksum,
        "gridcrew_command_id": str(reference.command_id),
    }


class TemporalEvaluationWorkflowVerifier:
    def __init__(self, client: Client) -> None:
        self.client = client

    async def verify(
        self,
        reference: EvaluationWorkflowReference,
        *,
        run_id: str | None = None,
        first_run_id: str | None = None,
        activity_id: str | None = None,
        activity_type: str | None = None,
        closing: EvaluationWorkflowClosing | None = None,
    ) -> str:
        workflow_id = evaluation_workflow_id(reference.tenant_id, reference.run_id)
        handle = self.client.get_workflow_handle(workflow_id, run_id=run_id)
        description = await handle.describe(rpc_timeout=timedelta(seconds=10))
        if (
            description.id != workflow_id
            or description.namespace != self.client.namespace
            or (run_id is not None and description.run_id != run_id)
            or description.workflow_type != EVALUATION_WORKFLOW
            or description.task_queue != EVALUATION_WORKFLOW_QUEUE
            or await description.memo() != evaluation_memo(reference)
            or description.history_length > 8192
            or (activity_id is not None and description.status != WorkflowExecutionStatus.RUNNING)
        ):
            raise ValueError("Native evaluation does not match its persisted source")
        # Bind a retry to this exact Describe result, never a mutable latest Run.
        exact = self.client.get_workflow_handle(workflow_id, run_id=description.run_id)
        history = await exact.fetch_history(rpc_timeout=timedelta(seconds=10))
        if (
            not 1 <= len(history.events) <= 8192
            or sum(e.ByteSize() for e in history.events) > 8388608
            or history.events[0].event_type != EventType.EVENT_TYPE_WORKFLOW_EXECUTION_STARTED
        ):
            raise ValueError("Native evaluation History is incomplete or outside its bound")
        start = history.events[0].workflow_execution_started_event_attributes
        if (
            start.workflow_type.name != EVALUATION_WORKFLOW
            or start.task_queue.name != EVALUATION_WORKFLOW_QUEUE
            or (start.workflow_id and start.workflow_id != workflow_id)
            or start.parent_workflow_execution.workflow_id
            or start.attempt != 1
            or len(start.input.payloads) != 1
        ):
            raise ValueError("Native evaluation start is not the original technical workflow")
        decoded = await self.client.data_converter.decode(
            start.input.payloads, [EvaluationWorkflowReference]
        )
        if decoded != [reference]:
            raise ValueError("Native evaluation start has another original Run")
        first = start.first_execution_run_id or description.run_id
        if first_run_id is not None and first != first_run_id:
            raise ValueError("Native evaluation start belongs to another execution chain")
        if activity_id is not None:
            if activity_type not in {EVALUATION_OBSERVE, EVALUATION_CLOSE, EVALUATION_SAVE}:
                raise ValueError("Unexpected evaluation Activity")
            scheduled = [
                e.activity_task_scheduled_event_attributes
                for e in history.events
                if e.event_type == EventType.EVENT_TYPE_ACTIVITY_TASK_SCHEDULED
                and e.activity_task_scheduled_event_attributes.activity_id == activity_id
            ]
            if len(scheduled) != 1:
                raise ValueError("Evaluation Activity has no unique native scheduling event")
            event = scheduled[0]
            attempts = {
                EVALUATION_OBSERVE: (720,),
                EVALUATION_CLOSE: (1560,),
                EVALUATION_SAVE: (LEGACY_SCORE_ATTEMPT_SECONDS, SCORE_ATTEMPT_SECONDS),
            }[activity_type]
            schedule_timeout = {
                EVALUATION_OBSERVE: 2400,
                EVALUATION_CLOSE: 4800,
                EVALUATION_SAVE: SCORE_SCHEDULE_SECONDS,
            }[activity_type]
            if (
                event.activity_type.name != activity_type
                or event.task_queue.name != EVALUATION_QUEUE
                or event.start_to_close_timeout.ToTimedelta()
                not in tuple(timedelta(seconds=value) for value in attempts)
                or event.schedule_to_close_timeout.ToTimedelta()
                != timedelta(seconds=schedule_timeout)
                or event.heartbeat_timeout.ToTimedelta() != timedelta(seconds=30)
                or event.retry_policy.maximum_attempts != 3
                or len(event.input.payloads) != 1
            ):
                raise ValueError("Native evaluation Activity has another execution policy")
            expected = closing if activity_type == EVALUATION_SAVE else reference
            if expected is None or (closing is not None and closing.reference != reference):
                raise ValueError("Native evaluation result has another collection command")
            values = await self.client.data_converter.decode(event.input.payloads, [type(expected)])
            if values != [expected]:
                raise ValueError("Native evaluation Activity input differs from its command")
        return first
