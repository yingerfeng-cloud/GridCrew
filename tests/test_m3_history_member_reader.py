"""Actual private History getter with archived protobufs and explicit SDK read ports.

No live Temporal, database, model, HTTP service or credentials are used.
"""

import asyncio
import copy
from collections.abc import AsyncIterator, Callable
from datetime import UTC, timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest
from gridcrew_contracts.evaluation_native import EvaluationNativeTarget, EvaluationNativeUnavailable
from gridcrew_temporal_workflows.constants import (
    APPROVAL_WORKFLOW_NAME,
    TASK_WORKFLOW_NAME,
    TASK_WORKFLOW_TASK_QUEUE,
)
from gridcrew_temporal_workflows.evaluation_history import TemporalEvaluationHistoryReader
from temporalio.api.enums.v1 import EventType
from temporalio.api.history.v1 import HistoryEvent, WorkflowTaskCompletedEventAttributes
from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.service import RPCError, RPCStatusCode

from tests.fixtures.m3_evaluation_approvals import ApprovalHistoryFixture, history_hash
from tests.fixtures.m3_evaluation_history import HistoryFixture

MARKER = "synthetic-private-getter-detail"


class MemberReadPort:
    """Only describe/fetch are implemented: no query, command or write fallback."""

    def __init__(self, target: EvaluationNativeTarget, events: list[HistoryEvent]) -> None:
        self.target, self.events = target, events
        self.namespace = target.namespace
        self.calls: list[tuple[str, object]] = []
        self.pages: list[int] = []
        self.description = SimpleNamespace(
            namespace=target.namespace,
            id=target.workflow_id,
            run_id=target.run_id,
            workflow_type=TASK_WORKFLOW_NAME,
            task_queue=TASK_WORKFLOW_TASK_QUEUE,
            status=WorkflowExecutionStatus.COMPLETED,
            history_length=len(events),
            start_time=events[0].event_time.ToDatetime(tzinfo=UTC),
            close_time=events[-1].event_time.ToDatetime(tzinfo=UTC),
        )
        self.after_history: Callable[[], None] | None = None
        self.failure: BaseException | None = None
        self.failure_phase: str | None = None
        self.reader = TemporalEvaluationHistoryReader(cast(Client, self))
        self.describes = 0

    def get_workflow_handle(self, identity: str, *, run_id: str) -> "MemberReadPort":
        self.calls.append(("handle", (identity, run_id)))
        assert (identity, run_id) == (self.target.workflow_id, self.target.run_id)
        return self

    async def describe(self, **kwargs: Any) -> Any:
        self.calls.append(("describe", kwargs))
        self.describes += 1
        if self.failure is not None and self.failure_phase == (
            "before" if self.describes == 1 else "after"
        ):
            raise self.failure
        return copy.copy(self.description)

    async def fetch_history_events(self, **kwargs: Any) -> AsyncIterator[HistoryEvent]:
        self.calls.append(("fetch", kwargs))
        assert kwargs == {
            "page_size": 128,
            "wait_new_event": False,
            "rpc_timeout": timedelta(seconds=2),
        }
        for lower in range(0, len(self.events), kwargs["page_size"]):
            page = self.events[lower : lower + kwargs["page_size"]]
            self.pages.append(len(page))
            for event in page:
                yield event
            if self.failure is not None and self.failure_phase == "fetch":
                raise self.failure
            await asyncio.sleep(0)
        if self.after_history is not None:
            self.after_history()

    async def read(self, **kwargs: Any):  # type: ignore[no-untyped-def]
        return await self.reader.read_members(
            self.target,
            expected_history_checksum=history_hash(self.events)[0],
            **kwargs,
        )


async def port() -> MemberReadPort:
    f = await HistoryFixture.create()
    return MemberReadPort(f.target, f.events)


async def test_actual_archived_getter_only_reads_exact_physical_run_and_keeps_raw_protobuf() -> (
    None
):
    f = await port()
    originals = [event.SerializeToString(deterministic=True) for event in f.events]
    inventory = await f.read()
    assert inventory.walk_complete and inventory.history_checksum == history_hash(f.events)[0]
    assert inventory.owner.run_id == f.target.run_id
    assert inventory.owner.workflow_id == f.target.workflow_id
    assert inventory.owner.namespace == f.target.namespace
    assert inventory.summary().full_history_privacy == "not_established"
    assert [name for name, _ in f.calls] == ["handle", "describe", "fetch", "describe"]
    assert all(
        values == {"rpc_timeout": timedelta(seconds=2)}
        for name, values in f.calls
        if name == "describe"
    )
    assert [event.SerializeToString(deterministic=True) for event in f.events] == originals
    assert len(inventory.events) == len(f.events) and inventory.members


async def test_actual_archived_approval_workflow_uses_same_producer_with_explicit_type() -> None:
    archived = await ApprovalHistoryFixture.create()
    target = archived.native.target.model_copy(
        update={
            "workflow_id": archived.child.description.id,
            "run_id": archived.child.description.run_id,
        }
    )
    f = MemberReadPort(target, archived.child.events)
    f.description.workflow_type = APPROVAL_WORKFLOW_NAME
    inventory = await f.read(workflow_type=APPROVAL_WORKFLOW_NAME)
    assert inventory.walk_complete and inventory.events[0].attributes_descriptor
    assert inventory.owner.run_id == archived.child.description.run_id
    assert inventory.history_checksum == history_hash(archived.child.events)[0]
    assert len(inventory.events) == 28
    assert f.calls[0] == ("handle", (target.workflow_id, target.run_id))


async def test_multiple_sdk_pages_are_all_consumed_under_same_bound_and_source_hash() -> None:
    f = await port()
    first, last = f.events[0], f.events[-1]
    events = [first]
    for index in range(1, 269):
        event = HistoryEvent(
            event_id=index + 1,
            event_type=EventType.EVENT_TYPE_WORKFLOW_TASK_COMPLETED,
            workflow_task_completed_event_attributes=WorkflowTaskCompletedEventAttributes(),
        )
        event.event_time.FromDatetime(f.description.start_time + timedelta(microseconds=index))
        events.append(event)
    last.event_id = 270
    events.append(last)
    f.events = events
    f.description.history_length = 270
    inventory = await f.read()
    assert inventory.walk_complete and inventory.observed_event_count == 270
    assert f.pages == [128, 128, 14]
    assert inventory.history_checksum == history_hash(events)[0]


@pytest.mark.parametrize(
    "field,value",
    [
        ("namespace", "other-namespace"),
        ("id", "other-workflow"),
        ("run_id", "other-physical-run"),
        ("workflow_type", "UnrecognizedWorkflow"),
        ("task_queue", "other.queue"),
        ("history_length", 0),
        ("history_length", 4097),
        ("status", WorkflowExecutionStatus.RUNNING),
    ],
)
async def test_initial_unbounded_wrong_or_open_description_is_rejected_before_fetch(
    field: str,
    value: object,
) -> None:
    f = await port()
    setattr(f.description, field, value)
    with pytest.raises(EvaluationNativeUnavailable):
        await f.read()
    assert not f.pages and not any(name == "fetch" for name, _ in f.calls)


@pytest.mark.parametrize("change", ["namespace", "workflow_type", "checksum"])
async def test_invalid_requested_member_target_does_not_make_any_native_rpc(change: str) -> None:
    f = await port()
    target = (
        f.target.model_copy(update={"namespace": "other"}) if change == "namespace" else f.target
    )
    expected = "not-a-digest" if change == "checksum" else history_hash(f.events)[0]
    with pytest.raises(EvaluationNativeUnavailable):
        await f.reader.read_members(
            target,
            expected_history_checksum=expected,
            workflow_type="OtherWorkflow" if change == "workflow_type" else TASK_WORKFLOW_NAME,
        )
    assert not f.calls


@pytest.mark.parametrize(
    "field,value",
    [
        ("namespace", "replacement-namespace"),
        ("id", "replacement-workflow"),
        ("run_id", "replacement-run"),
        ("workflow_type", APPROVAL_WORKFLOW_NAME),
        ("task_queue", "replacement.queue"),
        ("history_length", 3),
        ("status", WorkflowExecutionStatus.FAILED),
        ("start_time", None),
        ("close_time", None),
    ],
)
async def test_description_changes_during_complete_fetch_never_return_inventory(
    field: str,
    value: object,
) -> None:
    f = await port()
    f.after_history = lambda: setattr(f.description, field, value)
    with pytest.raises(EvaluationNativeUnavailable):
        await f.read()
    assert f.describes == 2


@pytest.mark.parametrize("change", ["short", "gap", "duplicate_id", "bytes", "oversize"])
async def test_missing_changed_or_overlarge_original_source_cannot_return_partial_success(
    change: str,
) -> None:
    f = await port()
    expected = history_hash(f.events)[0]
    if change == "short":
        f.events.pop()
    elif change == "gap":
        f.events[1].event_id += 1
    elif change == "duplicate_id":
        f.events[1].event_id = f.events[0].event_id
    elif change == "bytes":
        f.events[0].workflow_execution_started_event_attributes.identity = MARKER
    else:
        f.events[0].workflow_execution_started_event_attributes.input.payloads[0].data = (
            b"x" * 8388609
        )
    with pytest.raises(EvaluationNativeUnavailable) as caught:
        await f.reader.read_members(f.target, expected_history_checksum=expected)
    assert MARKER not in str(caught.value)


@pytest.mark.parametrize("phase", ["before", "fetch", "after"])
@pytest.mark.parametrize("kind", ["rpc", "timeout", "invalid"])
async def test_sdk_read_failures_are_fixed_and_keep_private_details_outside_error(
    phase: str,
    kind: str,
) -> None:
    f = await port()
    f.failure_phase = phase
    f.failure = (
        RPCError(MARKER, RPCStatusCode.UNAVAILABLE, b"synthetic-private-rpc-bytes")
        if kind == "rpc"
        else TimeoutError(MARKER)
        if kind == "timeout"
        else ValueError(MARKER)
    )
    with pytest.raises(EvaluationNativeUnavailable) as caught:
        await f.read()
    assert str(caught.value) == "evaluation.native.member_source_unavailable"
    assert MARKER not in str(caught.value) and caught.value.__cause__ is None


async def test_cancellation_propagates_original_object_without_extra_rpcs() -> None:
    f = await port()
    cancelled = asyncio.CancelledError("synthetic-only-cancel")
    f.failure, f.failure_phase = cancelled, "fetch"
    with pytest.raises(asyncio.CancelledError) as caught:
        await f.read()
    assert caught.value is cancelled and f.describes == 1


async def test_unknown_payload_keeps_complete_source_hash_but_incomplete_member_coverage() -> None:
    f = await port()
    payload = f.events[0].workflow_execution_started_event_attributes.input.payloads[0]
    payload.metadata["encoding"] = b"future/opaque"
    payload.data = b"Bearer synthetic-only-unknown-member-credential"
    inventory = await f.read()
    assert inventory.history_checksum == history_hash(f.events)[0]
    assert (
        not inventory.walk_complete and "unsupported_payload_encoding" in inventory.unverified_codes
    )
    assert "bearer_credential_material" in inventory.violation_codes
    assert inventory.full_history_privacy == "not_established"


@pytest.mark.parametrize(
    "change", ["absent_close", "wrong_close", "wrong_start", "terminal_status"]
)
async def test_closed_description_must_match_actual_first_and_terminal_protobuf_facts(
    change: str,
) -> None:
    f = await port()
    if change == "absent_close":
        f.description.close_time = None
    elif change == "wrong_close":
        f.description.close_time += timedelta(seconds=1)
    elif change == "wrong_start":
        f.description.start_time -= timedelta(seconds=1)
    else:
        f.description.status = WorkflowExecutionStatus.FAILED
    with pytest.raises(EvaluationNativeUnavailable):
        await f.read()


async def test_fetch_cannot_overrun_4096_events_even_if_description_claims_the_bound() -> None:
    f = await port()
    f.events = [
        HistoryEvent(
            event_id=index + 1,
            event_type=EventType.EVENT_TYPE_WORKFLOW_TASK_COMPLETED,
            workflow_task_completed_event_attributes=WorkflowTaskCompletedEventAttributes(),
        )
        for index in range(4097)
    ]
    f.description.history_length = 4096
    with pytest.raises(EvaluationNativeUnavailable, match="member_history_bound"):
        await f.read()
    assert f.describes == 1 and sum(f.pages) == 4097


async def test_closed_continue_as_new_run_is_read_without_following_the_latest_execution() -> None:
    from temporalio.api.history.v1 import WorkflowExecutionContinuedAsNewEventAttributes

    f = await port()
    terminal = f.events[-1]
    terminal.event_type = EventType.EVENT_TYPE_WORKFLOW_EXECUTION_CONTINUED_AS_NEW
    terminal.workflow_execution_continued_as_new_event_attributes.CopyFrom(
        WorkflowExecutionContinuedAsNewEventAttributes(new_execution_run_id="next-physical-run")
    )
    f.description.status = WorkflowExecutionStatus.CONTINUED_AS_NEW
    inventory = await f.read()
    assert inventory.walk_complete and inventory.owner.run_id == f.target.run_id
    handles = [value for name, value in f.calls if name == "handle"]
    assert handles == [(f.target.workflow_id, f.target.run_id)]
