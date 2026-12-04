"""Observe the original native Schedule wrapper and its actual Activity source."""

import hashlib
import json
from datetime import UTC, datetime, timedelta

from gridcrew_contracts import ScheduleWorkflowInput, StartScheduleOccurrenceInput
from gridcrew_contracts.formal_schedules import NativeScheduleStart
from temporalio.api.enums.v1 import EventType
from temporalio.client import Client, WorkflowExecutionStatus

from gridcrew_temporal_workflows.constants import (
    SCHEDULE_START_OCCURRENCE_ACTIVITY_NAME,
    SCHEDULE_WORKFLOW_NAME,
    TASK_CONTROL_TASK_QUEUE,
    TASK_WORKFLOW_TASK_QUEUE,
)


class TemporalScheduleOccurrenceVerifier:
    def __init__(self, client: Client) -> None:
        self.client = client

    async def verify(
        self, request: StartScheduleOccurrenceInput, temporal_schedule_id: str, activity_id: str
    ) -> NativeScheduleStart:
        handle = self.client.get_workflow_handle(request.workflow_id, run_id=request.run_id)
        description = await handle.describe(rpc_timeout=timedelta(seconds=10))
        if (
            description.id != request.workflow_id
            or description.run_id != request.run_id
            or description.namespace != self.client.namespace
            or description.workflow_type != SCHEDULE_WORKFLOW_NAME
            or description.task_queue != TASK_WORKFLOW_TASK_QUEUE
            or description.status != WorkflowExecutionStatus.RUNNING
            or description.history_length > 4096
        ):
            raise ValueError("Schedule occurrence is not its exact current native wrapper")
        history = await handle.fetch_history(rpc_timeout=timedelta(seconds=10))
        if (
            not 1 <= len(history.events) <= 4096
            or sum(e.ByteSize() for e in history.events) > 4194304
            or history.events[0].event_type != EventType.EVENT_TYPE_WORKFLOW_EXECUTION_STARTED
        ):
            raise ValueError("Schedule occurrence has no bounded original native history")
        event = history.events[0]
        started = event.workflow_execution_started_event_attributes
        if (
            started.workflow_type.name != SCHEDULE_WORKFLOW_NAME
            or started.task_queue.name != TASK_WORKFLOW_TASK_QUEUE
            or (started.workflow_id and started.workflow_id != request.workflow_id)
            or (started.first_execution_run_id or description.run_id) != request.run_id
            or started.parent_workflow_execution.workflow_id
            or started.attempt != 1
            or len(started.input.payloads) != 1
        ):
            raise ValueError("Schedule occurrence has another original native execution chain")
        expected = ScheduleWorkflowInput(
            schema_version=2,
            tenant_id=request.tenant_id,
            schedule_id=request.schedule_id,
            revision=request.revision,
        )
        if await self.client.data_converter.decode(
            started.input.payloads, [ScheduleWorkflowInput]
        ) != [expected]:
            raise ValueError("Schedule occurrence start has another frozen revision")
        try:
            by = json.loads(started.search_attributes.indexed_fields["TemporalScheduledById"].data)
            stamp = json.loads(
                started.search_attributes.indexed_fields["TemporalScheduledStartTime"].data
            )
            scheduled_at = datetime.fromisoformat(stamp)
        except (KeyError, TypeError, ValueError):
            raise ValueError("Schedule occurrence has no actual native Schedule metadata") from None
        if by != temporal_schedule_id or scheduled_at.tzinfo is None or scheduled_at.microsecond:
            raise ValueError("Schedule occurrence metadata differs from its original identity")
        scheduled = [
            e.activity_task_scheduled_event_attributes
            for e in history.events
            if e.event_type == EventType.EVENT_TYPE_ACTIVITY_TASK_SCHEDULED
            and e.activity_task_scheduled_event_attributes.activity_id == activity_id
        ]
        if activity_id != "start-formal-occurrence" or len(scheduled) != 1:
            raise ValueError("Schedule occurrence has no exact original Activity scheduling source")
        call = scheduled[0]
        if (
            call.activity_type.name != SCHEDULE_START_OCCURRENCE_ACTIVITY_NAME
            or call.task_queue.name != TASK_CONTROL_TASK_QUEUE
            or call.start_to_close_timeout.ToTimedelta() != timedelta(seconds=90)
            or call.schedule_to_close_timeout.ToTimedelta() != timedelta(minutes=5)
            or call.heartbeat_timeout.ToTimedelta() != timedelta(seconds=5)
            or call.retry_policy.maximum_attempts != 3
            or len(call.input.payloads) != 1
            or await self.client.data_converter.decode(
                call.input.payloads, [StartScheduleOccurrenceInput]
            )
            != [request]
        ):
            raise ValueError("Schedule occurrence Activity has another input or execution policy")
        return NativeScheduleStart(
            tenant_id=request.tenant_id,
            schedule_id=request.schedule_id,
            revision=request.revision,
            scheduled_at=scheduled_at.astimezone(UTC),
            workflow_id=request.workflow_id,
            run_id=request.run_id,
            native_start_checksum=hashlib.sha256(
                event.SerializeToString(deterministic=True)
            ).hexdigest(),
        )
