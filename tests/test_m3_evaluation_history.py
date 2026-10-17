"""History parsing with explicit SDK transport doubles; actual SDK checks use the Task kernel."""

import asyncio
import json
from datetime import timedelta
from uuid import uuid4

import pytest
from gridcrew_contracts.evaluation_native import EvaluationNativeUnavailable
from gridcrew_temporal_workflows.model_execution import COGNITIVE_ACTIVITY_NAME
from temporalio.api.enums.v1 import EventType
from temporalio.api.failure.v1 import Failure
from temporalio.api.history.v1 import (
    ActivityTaskCanceledEventAttributes,
    WorkflowExecutionFailedEventAttributes,
)
from temporalio.client import WorkflowExecutionStatus

from tests.fixtures.m3_evaluation_history import HistoryFixture


async def test_complete_archived_native_history_only_uses_pinned_read_rpcs() -> None:
    f = await HistoryFixture.create()
    source = await f.reader.read_run(f.target)
    assert source.status == "completed" and source.result is not None
    assert source.event_count == len(f.events) and source.assessment == "not_scored"
    assert f.requested == (f.target.workflow_id, f.target.run_id)
    assert f.calls == ["handle", "describe", "history", "describe"]
    assert any(a.fact is not None and a.fact.kind == "cognition" for a in source.activities)
    assert "content_summary" not in source.model_dump_json()
    assert source.target.workflow_build_id == "software-expected-contract-build"
    assert "software-expected-contract-build" not in source.worker_build_ids


@pytest.mark.parametrize(
    "field",
    [
        "tenant_id",
        "task_id",
        "organization_id",
        "workspace_id",
        "execution_principal_id",
        "input_digest",
        "release_checksum",
    ],
)
async def test_unrelated_task_scope_actor_or_input_cannot_be_read_as_the_requested_source(
    field: str,
) -> None:
    f = await HistoryFixture.create()
    target = f.target.model_copy(
        update={field: "a" * 64 if "digest" in field or "checksum" in field else uuid4()}
    )
    with pytest.raises(EvaluationNativeUnavailable):
        await f.reader.read_run(target)


@pytest.mark.parametrize("field", ["namespace", "workflow_id", "run_id"])
async def test_other_native_namespace_or_physical_run_is_rejected(field: str) -> None:
    f = await HistoryFixture.create()
    with pytest.raises(EvaluationNativeUnavailable):
        await f.reader.read_run(f.target.model_copy(update={field: "other-native-reference"}))
    assert "history" not in f.calls


@pytest.mark.parametrize(
    "field,value",
    [("history_length", 4097), ("workflow_type", "OtherWorkflow"), ("task_queue", "other.queue")],
)
async def test_unknown_workflow_or_unbounded_description_is_rejected_before_fetch(
    field: str, value: object
) -> None:
    f = await HistoryFixture.create()
    setattr(f.description, field, value)
    with pytest.raises(EvaluationNativeUnavailable):
        await f.reader.read_run(f.target)
    assert "history" not in f.calls


@pytest.mark.parametrize(
    "change",
    [
        "gap",
        "short",
        "oversize",
        "duplicate_terminal",
        "wrong_started_link",
        "duplicate_json",
        "encoding",
    ],
)
async def test_incomplete_or_tampered_history_never_returns_partial_success(change: str) -> None:
    f = await HistoryFixture.create()
    model = next(
        e
        for e in f.events
        if e.HasField("activity_task_scheduled_event_attributes")
        and e.activity_task_scheduled_event_attributes.activity_type.name == COGNITIVE_ACTIVITY_NAME
    )
    if change == "gap":
        f.events[2].event_id += 1
    elif change == "short":
        f.events.pop()
    elif change == "oversize":
        model.activity_task_scheduled_event_attributes.input.payloads[0].data = b"x" * 8388609
    elif change == "duplicate_terminal":
        first = next(e for e in f.events if e.HasField("activity_task_completed_event_attributes"))
        second = next(
            e
            for e in f.events
            if e.HasField("activity_task_completed_event_attributes") and e is not first
        )
        second.activity_task_completed_event_attributes.scheduled_event_id = (
            first.activity_task_completed_event_attributes.scheduled_event_id
        )
    elif change == "wrong_started_link":
        terminal = next(
            e for e in f.events if e.HasField("activity_task_completed_event_attributes")
        )
        terminal.activity_task_completed_event_attributes.started_event_id = 9999
    elif change == "duplicate_json":
        model.activity_task_scheduled_event_attributes.input.payloads[
            0
        ].data = b'{"operation":"plan","operation":"repair"}'
    else:
        model.activity_task_scheduled_event_attributes.input.payloads[0].metadata["encoding"] = (
            b"unknown/codec"
        )
    with pytest.raises(EvaluationNativeUnavailable):
        await f.reader.read_run(f.target)


@pytest.mark.parametrize(
    "field,value",
    [
        ("history_length", 999),
        ("status", WorkflowExecutionStatus.RUNNING),
        ("run_id", "replacement-run"),
    ],
)
async def test_native_changes_during_read_invalidate_the_snapshot(
    field: str, value: object
) -> None:
    f = await HistoryFixture.create()
    f.after_history = lambda: setattr(f.description, field, value)
    with pytest.raises(EvaluationNativeUnavailable):
        await f.reader.read_run(f.target)


async def test_native_time_mismatch_and_absent_close_are_not_inferred_from_projection_status() -> (
    None
):
    f = await HistoryFixture.create()
    f.description.close_time += timedelta(seconds=1)
    with pytest.raises(EvaluationNativeUnavailable):
        await f.reader.read_run(f.target)
    f = await HistoryFixture.create()
    f.description.status, f.description.close_time = WorkflowExecutionStatus.RUNNING, None
    with pytest.raises(EvaluationNativeUnavailable):
        await f.reader.read_run(f.target)


async def test_unknown_activity_is_preserved_instead_of_being_counted_as_zero_operations() -> None:
    f = await HistoryFixture.create()
    event = next(e for e in f.events if e.HasField("activity_task_scheduled_event_attributes"))
    event.activity_task_scheduled_event_attributes.activity_type.name = (
        "unknown.platform.activity.v1"
    )
    source = await f.reader.read_run(f.target)
    assert source.activities[0].activity_type == "unknown.platform.activity.v1"
    assert source.activities[0].fact is None and source.assessment == "not_scored"


async def test_failure_messages_and_unknown_types_are_not_exported_as_source_metadata() -> None:
    f = await HistoryFixture.create()
    failure = Failure(message="private-source-marker", stack_trace="private-stack-marker")
    failure.application_failure_info.type = "private-type-marker"
    f.events[-1].workflow_execution_failed_event_attributes.CopyFrom(
        WorkflowExecutionFailedEventAttributes(failure=failure)
    )
    f.events[-1].event_type = EventType.EVENT_TYPE_WORKFLOW_EXECUTION_FAILED
    f.description.status = WorkflowExecutionStatus.FAILED
    source = await f.reader.read_run(f.target)
    assert (
        source.status == "failed"
        and source.result is None
        and source.failure_code == "native.failure"
    )
    assert "private-" not in source.model_dump_json()


async def test_final_content_summary_is_not_part_of_private_native_references() -> None:
    f = await HistoryFixture.create()
    payload = f.events[-1].workflow_execution_completed_event_attributes.result.payloads[0]
    value = json.loads(payload.data)
    value["content_summary"] = {"private": "private-result-marker"}
    payload.data = json.dumps(value).encode()
    source = await f.reader.read_run(f.target)
    assert "private-result-marker" not in source.model_dump_json()


@pytest.mark.parametrize("started_id", [-1, 0])
async def test_unknown_cancel_start_marker_preserves_independent_attempt_observations(
    started_id: int,
) -> None:
    f = await HistoryFixture.create()
    event = next(e for e in f.events if e.HasField("activity_task_completed_event_attributes"))
    scheduled = event.activity_task_completed_event_attributes.scheduled_event_id
    event.activity_task_canceled_event_attributes.CopyFrom(
        ActivityTaskCanceledEventAttributes(
            scheduled_event_id=scheduled,
            started_event_id=started_id,
        )
    )
    event.event_type = EventType.EVENT_TYPE_ACTIVITY_TASK_CANCELED
    source = await f.reader.read_run(f.target)
    activity = next(a for a in source.activities if a.scheduled_event_id == scheduled)
    assert activity.state == "canceled" and activity.result_checksum is None
    assert activity.terminal_started_event_id == started_id and activity.last_started_attempt == 1


@pytest.mark.parametrize(
    "error", [TimeoutError("private-transport-marker"), asyncio.CancelledError()]
)
async def test_partial_transport_failure_does_not_leak_error_text_or_retry(
    error: BaseException,
) -> None:
    f = await HistoryFixture.create()
    f.read_error = error
    with pytest.raises(
        asyncio.CancelledError
        if isinstance(error, asyncio.CancelledError)
        else EvaluationNativeUnavailable
    ) as rejected:
        await f.reader.read_run(f.target)
    assert f.calls.count("history") == 1 and "private-transport-marker" not in str(rejected.value)
