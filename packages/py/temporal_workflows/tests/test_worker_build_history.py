"""Pure native metadata validation fixtures; real Worker execution is tested separately."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from gridcrew_contracts import TaskRunContinuation, TaskWorkflowInput
from gridcrew_temporal_workflows import DATA_CONVERTER, TASK_WORKFLOW_NAME, TASK_WORKFLOW_TASK_QUEUE
from gridcrew_temporal_workflows.history import (
    ContinuationObservationPending,
    verify_continuation_histories,
    verify_worker_build_history,
)
from temporalio.api.common.v1 import Payloads, WorkerVersionStamp, WorkflowType
from temporalio.api.enums.v1 import EventType
from temporalio.api.history.v1 import (
    HistoryEvent,
    WorkflowExecutionContinuedAsNewEventAttributes,
    WorkflowExecutionStartedEventAttributes,
    WorkflowTaskCompletedEventAttributes,
)
from temporalio.api.taskqueue.v1 import TaskQueue
from temporalio.client import WorkflowHistory


async def _started(request: TaskWorkflowInput, workflow_id: str, run_id: str) -> HistoryEvent:
    event = HistoryEvent(
        event_id=1,
        event_type=EventType.Value("EVENT_TYPE_WORKFLOW_EXECUTION_STARTED"),
        workflow_execution_started_event_attributes=WorkflowExecutionStartedEventAttributes(
            workflow_id=workflow_id,
            original_execution_run_id=run_id,
            first_execution_run_id=run_id,
            workflow_type=WorkflowType(name=TASK_WORKFLOW_NAME),
            task_queue=TaskQueue(name=TASK_WORKFLOW_TASK_QUEUE),
            input=Payloads(payloads=await DATA_CONVERTER.encode([request])),
            inherited_build_id="previous-run-build-is-not-new-run-evidence",
        ),
    )
    event.event_time.FromDatetime(datetime.now(UTC))
    return event


async def test_empty_history_is_rejected_without_an_invented_build() -> None:
    with pytest.raises(ValueError, match="execution identity"):
        await verify_worker_build_history(
            WorkflowHistory("empty", []),
            workflow_id="empty",
            run_id=str(uuid4()),
            tenant_id=uuid4(),
            task_id=uuid4(),
        )


async def test_started_or_inherited_build_is_not_a_completed_worker_observation() -> None:
    request = TaskWorkflowInput(
        tenant_id=uuid4(), task_id=uuid4(), correlation_id="unit", trace_id="a" * 32
    )
    run_id = str(uuid4())
    event = await _started(request, "unit-build", run_id)
    assert (
        await verify_worker_build_history(
            WorkflowHistory("unit-build", [event]),
            workflow_id="unit-build",
            run_id=run_id,
            tenant_id=request.tenant_id,
            task_id=request.task_id,
        )
        == ()
    )


async def test_build_observations_require_scoped_started_payload_and_native_completed_stamp() -> (
    None
):
    request = TaskWorkflowInput(
        tenant_id=uuid4(), task_id=uuid4(), correlation_id="unit", trace_id="a" * 32
    )
    run_id = str(uuid4())
    started = await _started(request, "unit-build", run_id)
    completed = HistoryEvent(
        event_id=4,
        event_type=EventType.Value("EVENT_TYPE_WORKFLOW_TASK_COMPLETED"),
        workflow_task_completed_event_attributes=WorkflowTaskCompletedEventAttributes(
            worker_version=WorkerVersionStamp(build_id="actual-stamp-unit-fixture")
        ),
    )
    completed.event_time.CopyFrom(started.event_time)
    history = WorkflowHistory("unit-build", [started, completed])
    observed = await verify_worker_build_history(
        history,
        workflow_id="unit-build",
        run_id=run_id,
        tenant_id=request.tenant_id,
        task_id=request.task_id,
    )
    assert len(observed) == 1
    assert observed[0].event_id == 4 and observed[0].build_id == "actual-stamp-unit-fixture"
    with pytest.raises(ValueError, match="scoped Task"):
        await verify_worker_build_history(
            history,
            workflow_id="unit-build",
            run_id=run_id,
            tenant_id=uuid4(),
            task_id=request.task_id,
        )


async def test_continuation_is_pending_until_the_new_run_completes_a_workflow_task() -> None:
    parent_id, run_id = str(uuid4()), str(uuid4())
    request = TaskWorkflowInput(
        tenant_id=uuid4(), task_id=uuid4(), correlation_id="unit", trace_id="a" * 32
    )
    carried = request.model_copy(
        update={
            "continuation": TaskRunContinuation(
                run_generation=2,
                parent_run_id=parent_id,
                approval_round=9,
                input_round=8,
                approver_principal_id=uuid4(),
                input_digest="a" * 64,
                input_revision_id=uuid4(),
                source_checksum="b" * 64,
                output_checksum="c" * 64,
                output_size_bytes=1,
            )
        }
    )
    parent_start = await _started(request, "unit-build", parent_id)
    current_start = await _started(carried, "unit-build", run_id)
    current_start.workflow_execution_started_event_attributes.continued_execution_run_id = parent_id
    current_start.workflow_execution_started_event_attributes.first_execution_run_id = parent_id
    closed = HistoryEvent(
        event_id=10,
        event_type=EventType.Value("EVENT_TYPE_WORKFLOW_EXECUTION_CONTINUED_AS_NEW"),
        workflow_execution_continued_as_new_event_attributes=WorkflowExecutionContinuedAsNewEventAttributes(
            new_execution_run_id=run_id,
            workflow_type=WorkflowType(name=TASK_WORKFLOW_NAME),
            task_queue=TaskQueue(name=TASK_WORKFLOW_TASK_QUEUE),
            input=Payloads(payloads=await DATA_CONVERTER.encode([carried])),
        ),
    )
    closed.event_time.CopyFrom(parent_start.event_time)
    with pytest.raises(ContinuationObservationPending, match="Workflow Task"):
        await verify_continuation_histories(
            WorkflowHistory("unit-build", [parent_start, closed]),
            WorkflowHistory("unit-build", [current_start]),
            workflow_id="unit-build",
            parent_run_id=parent_id,
            run_id=run_id,
            tenant_id=request.tenant_id,
            task_id=request.task_id,
        )
