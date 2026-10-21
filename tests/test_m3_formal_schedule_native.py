"""Native verifier over SDK/protobuf vectors; not native Schedule Server acceptance."""

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from google.protobuf.duration_pb2 import Duration
from gridcrew_contracts import ScheduleWorkflowInput, StartScheduleOccurrenceInput
from gridcrew_temporal_workflows import DATA_CONVERTER
from gridcrew_temporal_workflows.constants import (
    SCHEDULE_START_OCCURRENCE_ACTIVITY_NAME,
    SCHEDULE_WORKFLOW_NAME,
    TASK_CONTROL_TASK_QUEUE,
    TASK_WORKFLOW_TASK_QUEUE,
)
from gridcrew_temporal_workflows.schedule_execution import TemporalScheduleOccurrenceVerifier
from temporalio.api.common.v1 import (
    ActivityType,
    Payload,
    Payloads,
    RetryPolicy,
    SearchAttributes,
    WorkflowType,
)
from temporalio.api.enums.v1 import EventType
from temporalio.api.history.v1 import (
    ActivityTaskScheduledEventAttributes,
    HistoryEvent,
    WorkflowExecutionStartedEventAttributes,
)
from temporalio.api.taskqueue.v1 import TaskQueue
from temporalio.client import Client, WorkflowExecutionStatus


async def vector() -> Any:
    request = StartScheduleOccurrenceInput(
        schema_version=2,
        tenant_id=uuid4(),
        schedule_id=uuid4(),
        revision=1,
        workflow_id="declared-schedule-history-vector",
        run_id=str(uuid4()),
    )
    temporal_id = f"gc-schedule-v1-{request.tenant_id.hex}-{request.schedule_id.hex}"
    original = ScheduleWorkflowInput(
        schema_version=2,
        tenant_id=request.tenant_id,
        schedule_id=request.schedule_id,
        revision=request.revision,
    )
    source = WorkflowExecutionStartedEventAttributes(
        workflow_id=request.workflow_id,
        workflow_type=WorkflowType(name=SCHEDULE_WORKFLOW_NAME),
        task_queue=TaskQueue(name=TASK_WORKFLOW_TASK_QUEUE),
        first_execution_run_id=request.run_id,
        attempt=1,
        input=Payloads(payloads=await DATA_CONVERTER.encode([original])),
        search_attributes=SearchAttributes(
            indexed_fields={
                "TemporalScheduledById": Payload(data=json.dumps(temporal_id).encode()),
                "TemporalScheduledStartTime": Payload(data=b'"2026-10-21T00:00:00+00:00"'),
            }
        ),
    )
    call = ActivityTaskScheduledEventAttributes(
        activity_id="start-formal-occurrence",
        activity_type=ActivityType(name=SCHEDULE_START_OCCURRENCE_ACTIVITY_NAME),
        task_queue=TaskQueue(name=TASK_CONTROL_TASK_QUEUE),
        input=Payloads(payloads=await DATA_CONVERTER.encode([request])),
        start_to_close_timeout=Duration(seconds=90),
        schedule_to_close_timeout=Duration(seconds=300),
        heartbeat_timeout=Duration(seconds=5),
        retry_policy=RetryPolicy(maximum_attempts=3),
    )
    events = [
        HistoryEvent(
            event_id=1,
            event_type=EventType.EVENT_TYPE_WORKFLOW_EXECUTION_STARTED,
            workflow_execution_started_event_attributes=source,
        ),
        HistoryEvent(
            event_id=2,
            event_type=EventType.EVENT_TYPE_ACTIVITY_TASK_SCHEDULED,
            activity_task_scheduled_event_attributes=call,
        ),
    ]
    description = SimpleNamespace(
        id=request.workflow_id,
        run_id=request.run_id,
        namespace="software-native-source",
        workflow_type=SCHEDULE_WORKFLOW_NAME,
        task_queue=TASK_WORKFLOW_TASK_QUEUE,
        status=WorkflowExecutionStatus.RUNNING,
        history_length=2,
    )

    class Handle:
        async def describe(self, **kwargs: object) -> Any:
            return description

        async def fetch_history(self, **kwargs: object) -> Any:
            return SimpleNamespace(events=events)

    client = SimpleNamespace(
        namespace="software-native-source",
        data_converter=DATA_CONVERTER,
        get_workflow_handle=lambda *a, **k: Handle(),
    )
    return SimpleNamespace(
        request=request,
        temporal_id=temporal_id,
        source=events[0].workflow_execution_started_event_attributes,
        call=events[1].activity_task_scheduled_event_attributes,
        events=events,
        description=description,
        verifier=TemporalScheduleOccurrenceVerifier(cast(Client, client)),
    )


async def test_verifier_reads_original_start_and_activity_without_client_authority() -> None:
    v = await vector()
    observed = await v.verifier.verify(v.request, v.temporal_id, "start-formal-occurrence")
    assert observed.scheduled_at == datetime(2026, 10, 21, tzinfo=UTC)
    assert observed.revision == 1 and observed.run_id == v.request.run_id
    assert len(observed.native_start_checksum) == 64


@pytest.mark.parametrize(
    "case",
    [
        "namespace",
        "run",
        "queue",
        "closed",
        "first_run",
        "v1",
        "revision",
        "foreign_schedule",
        "missing_metadata",
        "naive_time",
        "fractional_time",
        "activity_input",
        "activity_queue",
        "activity_timeout",
        "missing_activity",
        "history_bound",
    ],
)
async def test_verifier_rejects_unrelated_incomplete_or_unbounded_native_sources(case: str) -> None:
    v = await vector()
    if case == "namespace":
        v.description.namespace = "another-namespace"
    elif case == "run":
        v.description.run_id = str(uuid4())
    elif case == "queue":
        v.description.task_queue = "untrusted-queue"
    elif case == "closed":
        v.description.status = WorkflowExecutionStatus.COMPLETED
    elif case == "first_run":
        v.source.first_execution_run_id = str(uuid4())
    elif case in {"v1", "revision"}:
        original = ScheduleWorkflowInput(
            schema_version=1 if case == "v1" else 2,
            tenant_id=v.request.tenant_id,
            schedule_id=v.request.schedule_id,
            revision=2 if case == "revision" else 1,
        )
        v.source.input.CopyFrom(Payloads(payloads=await DATA_CONVERTER.encode([original])))
    elif case == "foreign_schedule":
        v.source.search_attributes.indexed_fields["TemporalScheduledById"].data = b'"other"'
    elif case == "missing_metadata":
        v.source.ClearField("search_attributes")
    elif case in {"naive_time", "fractional_time"}:
        stamp = (
            "2026-10-21T00:00:00" if case == "naive_time" else "2026-10-21T00:00:00.000001+00:00"
        )
        v.source.search_attributes.indexed_fields["TemporalScheduledStartTime"].data = json.dumps(
            stamp
        ).encode()
    elif case == "activity_input":
        altered = v.request.model_copy(update={"revision": 2})
        v.call.input.CopyFrom(Payloads(payloads=await DATA_CONVERTER.encode([altered])))
    elif case == "activity_queue":
        v.call.task_queue.name = "other-controls"
    elif case == "activity_timeout":
        v.call.start_to_close_timeout.seconds = 20
    elif case == "missing_activity":
        v.events.pop()
    else:
        v.description.history_length = 5000
    with pytest.raises(ValueError):
        await v.verifier.verify(v.request, v.temporal_id, "start-formal-occurrence")
