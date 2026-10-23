"""History parsing with explicit SDK transport doubles; actual SDK checks use the Task kernel."""

import asyncio
import json
from datetime import timedelta
from uuid import uuid4

import pytest
from gridcrew_contracts.evaluation_native import (
    EvaluationNativeRun,
    EvaluationNativeUnavailable,
    NativeDeliveryFact,
    NativeRecordResultFact,
)
from gridcrew_temporal_workflows import DATA_CONVERTER
from gridcrew_temporal_workflows.model_execution import COGNITIVE_ACTIVITY_NAME
from gridcrew_temporal_workflows.task_agent import DELIVER, RECORD_RESULT
from pydantic import ValidationError
from temporalio.api.common.v1 import Payload, Payloads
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
    assert source.original_result is not None
    assert "content_summary" not in source.result.model_dump_json()
    assert source.original_result.content_summary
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


async def test_final_summary_is_absent_from_reference_but_kept_as_private_original() -> None:
    f = await HistoryFixture.create()
    payload = f.events[-1].workflow_execution_completed_event_attributes.result.payloads[0]
    value = json.loads(payload.data)
    value["content_summary"] = {"private": "private-result-marker"}
    payload.data = json.dumps(value).encode()
    original_bytes = tuple(e.SerializeToString(deterministic=True) for e in f.events)
    source = await f.reader.read_run(f.target)
    assert source.result is not None and source.original_result is not None
    assert "private-result-marker" not in source.result.model_dump_json()
    assert source.original_result.model_dump(mode="json") == value
    assert source.original_result.content_summary == {"private": "private-result-marker"}
    assert "private-result-marker" not in repr(source)
    assert source.assessment == "not_scored"
    assert tuple(e.SerializeToString(deterministic=True) for e in f.events) == original_bytes


def _activity_payload(f: HistoryFixture, name: str, *, result: bool) -> Payload:
    scheduled = next(
        e
        for e in f.events
        if e.HasField("activity_task_scheduled_event_attributes")
        and e.activity_task_scheduled_event_attributes.activity_type.name == name
    )
    if not result:
        return scheduled.activity_task_scheduled_event_attributes.input.payloads[0]
    completed = next(
        e
        for e in f.events
        if e.HasField("activity_task_completed_event_attributes")
        and e.activity_task_completed_event_attributes.scheduled_event_id == scheduled.event_id
    )
    return completed.activity_task_completed_event_attributes.result.payloads[0]


@pytest.mark.parametrize("name", [DELIVER, RECORD_RESULT])
async def test_private_original_delivery_and_record_input_keep_all_original_fields(
    name: str,
) -> None:
    f = await HistoryFixture.create()
    payload = _activity_payload(f, name, result=name == DELIVER)
    value = json.loads(payload.data)
    full = value if name == DELIVER else value["result"]
    full["content_summary"] = {"original_text": ["synthetic-original-delivery-text", {"n": 7}]}
    full["operation_id"], full["source_artifact_id"] = str(uuid4()), str(uuid4())
    full["source_artifact_version"] = 9
    payload.data = json.dumps(value).encode()
    original_bytes = tuple(e.SerializeToString(deterministic=True) for e in f.events)
    source = await f.reader.read_run(f.target)
    fact = next(a.fact for a in source.activities if a.activity_type == name)
    if name == DELIVER:
        assert isinstance(fact, NativeDeliveryFact)
        assert fact.original_result is not None and fact.result is not None
        assert "synthetic-original-delivery-text" not in fact.result.model_dump_json()
        assert fact.original_result.model_dump(mode="json") == full
    else:
        assert isinstance(fact, NativeRecordResultFact)
        assert fact.request.model_dump(mode="json") == value
        assert fact.request.result.model_dump(mode="json") == full
    assert "synthetic-original-delivery-text" not in repr(source)
    assert source.assessment == "not_scored"
    assert tuple(e.SerializeToString(deterministic=True) for e in f.events) == original_bytes


@pytest.mark.parametrize(
    "field",
    [
        "tenant_id",
        "task_id",
        "workflow_id",
        "run_id",
        "source_checksum",
        "output_artifact_id",
        "output_artifact_version",
        "output_checksum",
        "evidence_id",
        "byte_count",
    ],
)
async def test_full_final_result_cannot_contradict_target_or_reference(field: str) -> None:
    f = await HistoryFixture.create()
    source = await f.reader.read_run(f.target)
    value = source.model_dump(mode="json")
    original = value["original_result"]
    old = original[field]
    original[field] = (
        old + 1
        if type(old) is int
        else "f" * 64
        if "checksum" in field
        else "other-native-run"
        if field in {"workflow_id", "run_id"}
        else str(uuid4())
    )
    with pytest.raises(ValidationError, match="Original Workflow result"):
        EvaluationNativeRun.model_validate(value)


@pytest.mark.parametrize(
    "field",
    [
        "task_id",
        "source_checksum",
        "output_artifact_id",
        "output_artifact_version",
        "output_checksum",
        "evidence_id",
        "byte_count",
    ],
)
async def test_full_delivery_cannot_contradict_request_or_reference(field: str) -> None:
    f = await HistoryFixture.create()
    source = await f.reader.read_run(f.target)
    fact = next(a.fact for a in source.activities if a.activity_type == DELIVER)
    assert isinstance(fact, NativeDeliveryFact)
    value = fact.model_dump(mode="json")
    original = value["original_result"]
    old = original[field]
    original[field] = (
        old + 1 if type(old) is int else "f" * 64 if "checksum" in field else str(uuid4())
    )
    with pytest.raises(ValidationError, match="Original delivery result"):
        NativeDeliveryFact.model_validate(value)


async def test_old_native_sources_omit_absent_original_fields_without_minting_content() -> None:
    f = await HistoryFixture.create()
    source = await f.reader.read_run(f.target)
    value = source.model_dump(mode="json")
    del value["original_result"]
    for activity in value["activities"]:
        fact = activity["fact"]
        if fact is not None and fact["kind"] == "delivery":
            del fact["original_result"]
        elif fact is not None and fact["kind"] == "record_result":
            activity["fact"] = None
    restored = EvaluationNativeRun.model_validate(value)
    assert restored.original_result is None
    assert restored.model_dump(mode="json") == value
    assert "original_result" not in restored.model_dump_json()


@pytest.mark.parametrize("name", [DELIVER, RECORD_RESULT])
async def test_failed_delivery_chain_activity_keeps_request_without_inventing_result(
    name: str,
) -> None:
    f = await HistoryFixture.create()
    original = await f.reader.read_run(f.target)
    fact = next(a.fact for a in original.activities if a.activity_type == name)
    assert isinstance(fact, NativeDeliveryFact | NativeRecordResultFact)
    inputs = await DATA_CONVERTER.encode([fact.request])
    observed = await f.reader._fact(name, Payloads(payloads=inputs), None, f.target)
    assert isinstance(observed, NativeDeliveryFact | NativeRecordResultFact)
    assert observed.request == fact.request and observed.result is None
    if isinstance(observed, NativeDeliveryFact):
        assert observed.original_result is None


@pytest.mark.parametrize(
    "side,field",
    [
        ("request", "tenant_id"),
        ("request", "task_id"),
        ("input_result", "task_id"),
        ("output", "task_id"),
        ("output", "input_digest"),
        ("output", "employee_release_checksum"),
    ],
)
async def test_record_result_checks_original_task_and_preparation_binding(
    side: str, field: str
) -> None:
    f = await HistoryFixture.create()
    payload = _activity_payload(f, RECORD_RESULT, result=side == "output")
    value = json.loads(payload.data)
    target = value if side == "output" else value["request" if side == "request" else "result"]
    target[field] = (
        "f" * 64 if field in {"input_digest", "employee_release_checksum"} else str(uuid4())
    )
    payload.data = json.dumps(value).encode()
    with pytest.raises(EvaluationNativeUnavailable):
        await f.reader.read_run(f.target)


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
