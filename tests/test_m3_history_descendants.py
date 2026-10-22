"""Actual descendant observer over archived protobufs and explicit SDK transport ports."""

import asyncio
import copy
import json
from datetime import UTC, timedelta
from typing import Any, cast
from uuid import UUID

import pytest
from gridcrew_temporal_workflows.evaluation_history_descendants import (
    observe_history_descendants,
)
from temporalio.api.enums.v1 import EventType
from temporalio.api.failure.v1 import Failure
from temporalio.api.history.v1 import (
    ChildWorkflowExecutionCanceledEventAttributes,
    ChildWorkflowExecutionFailedEventAttributes,
    ChildWorkflowExecutionTerminatedEventAttributes,
    ChildWorkflowExecutionTimedOutEventAttributes,
    StartChildWorkflowExecutionFailedEventAttributes,
    WorkflowExecutionCanceledEventAttributes,
    WorkflowExecutionContinuedAsNewEventAttributes,
    WorkflowExecutionFailedEventAttributes,
    WorkflowExecutionTerminatedEventAttributes,
    WorkflowExecutionTimedOutEventAttributes,
)
from temporalio.client import Client, WorkflowExecutionStatus

from tests.fixtures.m3_evaluation_approvals import (
    ApprovalHistoryFixture,
    HistoryPort,
    history_hash,
)

_MARKER = "Bearer synthetic-only-for-descendant-privacy-test"


class Authorizer:
    def __init__(self, reject_at: int | None = None) -> None:
        self.calls: list[UUID] = []
        self.reject_at = reject_at

    async def __call__(self, approval_id: UUID) -> None:
        self.calls.append(approval_id)
        if len(self.calls) == self.reject_at:
            raise PermissionError("software current approval permission revoked")


def initiated(f: ApprovalHistoryFixture) -> Any:
    return next(
        e
        for e in f.parent.events
        if e.HasField("start_child_workflow_execution_initiated_event_attributes")
    )


def terminal(f: ApprovalHistoryFixture) -> Any:
    return next(
        e
        for e in f.parent.events
        if e.HasField("child_workflow_execution_completed_event_attributes")
    )


async def read(f: ApprovalHistoryFixture, authorization: Any = None, *, client: Any = None) -> Any:
    return await observe_history_descendants(
        cast(Client, f if client is None else client),
        f.native.target,
        f.parent.events,
        history_checksum=history_hash(f.parent.events)[0],
        authorize_child=authorization,
    )


async def test_all_original_child_bytes_are_observed_without_successful_step_selection() -> None:
    f, auth = await ApprovalHistoryFixture.create(), Authorizer()
    result = await read(f, auth)
    assert result.expected_child_count == 1 and not result.unverified_codes
    assert len(result.runs) == 1
    observed = result.runs[0]
    assert observed.observation.history_checksum == history_hash(f.child.events)[0]
    assert observed.observation.event_count == len(f.child.events)
    assert observed.observation.walk_complete
    assert "content_source_graph_unbound" in observed.observation.unverified_codes
    assert auth.calls == [f.frame.approval_id] * 3
    assert f.calls == ["handle", "child:describe", "child:history", "child:describe"]


@pytest.mark.parametrize("decision", ["approved", "rejected", "changes_requested", "timed_out"])
async def test_all_approval_outcomes_are_collected_without_a_resumed_step(decision: str) -> None:
    f = await ApprovalHistoryFixture.create()
    parent_result = terminal(f).child_workflow_execution_completed_event_attributes.result
    result = f.child.events[-1].workflow_execution_completed_event_attributes.result
    value = json.loads(result.payloads[0].data)
    value["decision"] = decision
    result.payloads[0].data = json.dumps(value).encode()
    parent_result.CopyFrom(result)
    observed = await read(f, Authorizer())
    assert len(observed.runs) == 1 and not observed.unverified_codes


async def test_failed_child_raw_failure_is_observed_and_never_returned_as_text() -> None:
    f = await ApprovalHistoryFixture.create()
    parent = terminal(f)
    old = copy.deepcopy(parent.child_workflow_execution_completed_event_attributes)
    parent.event_type = EventType.EVENT_TYPE_CHILD_WORKFLOW_EXECUTION_FAILED
    parent.child_workflow_execution_failed_event_attributes.CopyFrom(
        ChildWorkflowExecutionFailedEventAttributes(
            initiated_event_id=old.initiated_event_id,
            started_event_id=old.started_event_id,
            workflow_execution=old.workflow_execution,
            workflow_type=old.workflow_type,
            failure=Failure(message=_MARKER),
        )
    )
    f.child.events[-1].event_type = EventType.EVENT_TYPE_WORKFLOW_EXECUTION_FAILED
    f.child.events[-1].workflow_execution_failed_event_attributes.CopyFrom(
        WorkflowExecutionFailedEventAttributes(failure=Failure(message=_MARKER))
    )
    f.child.description.status = WorkflowExecutionStatus.FAILED
    result = await read(f, Authorizer())
    assert not result.unverified_codes and result.runs[0].status == "failed"
    assert "bearer_credential_material" in result.runs[0].observation.violation_codes
    assert _MARKER not in result.model_dump_json()


@pytest.mark.parametrize(
    "status,child_type,workflow_type",
    [
        (
            "CANCELED",
            ChildWorkflowExecutionCanceledEventAttributes,
            WorkflowExecutionCanceledEventAttributes,
        ),
        (
            "TERMINATED",
            ChildWorkflowExecutionTerminatedEventAttributes,
            WorkflowExecutionTerminatedEventAttributes,
        ),
        (
            "TIMED_OUT",
            ChildWorkflowExecutionTimedOutEventAttributes,
            WorkflowExecutionTimedOutEventAttributes,
        ),
    ],
)
async def test_non_success_native_terminal_histories_are_not_omitted(
    status: str, child_type: Any, workflow_type: Any
) -> None:
    f = await ApprovalHistoryFixture.create()
    parent = terminal(f)
    old = copy.deepcopy(parent.child_workflow_execution_completed_event_attributes)
    parent.event_type = EventType.Value("EVENT_TYPE_CHILD_WORKFLOW_EXECUTION_" + status)
    getattr(parent, "child_workflow_execution_" + status.lower() + "_event_attributes").CopyFrom(
        child_type(
            initiated_event_id=old.initiated_event_id,
            started_event_id=old.started_event_id,
            workflow_execution=old.workflow_execution,
            workflow_type=old.workflow_type,
        )
    )
    f.child.events[-1].event_type = EventType.Value("EVENT_TYPE_WORKFLOW_EXECUTION_" + status)
    getattr(
        f.child.events[-1], "workflow_execution_" + status.lower() + "_event_attributes"
    ).CopyFrom(workflow_type())
    f.child.description.status = WorkflowExecutionStatus[status]
    result = await read(f, Authorizer())
    assert not result.unverified_codes and result.runs[0].status == status.lower()


async def test_no_child_needs_no_extra_rpc_or_approval_permission() -> None:
    f = await ApprovalHistoryFixture.create()
    events = [
        e for e in f.parent.events if "child_workflow" not in (e.WhichOneof("attributes") or "")
    ]
    result = await observe_history_descendants(
        cast(Client, f), f.native.target, events, history_checksum=history_hash(events)[0]
    )
    assert result.expected_child_count == 0 and not result.runs and not result.unverified_codes
    assert not f.calls


async def test_missing_approval_authorization_does_not_read_child() -> None:
    f = await ApprovalHistoryFixture.create()
    result = await read(f)
    assert result.unverified_codes == ("child_authorization_unavailable",)
    assert not result.runs and not f.calls


@pytest.mark.parametrize("reject_at", [1, 2, 3])
async def test_approval_revocation_before_after_and_final_read_propagates(reject_at: int) -> None:
    f = await ApprovalHistoryFixture.create()
    with pytest.raises(PermissionError, match="revoked"):
        await read(f, Authorizer(reject_at))
    assert ("child:history" in f.calls) == (reject_at != 1)


async def test_authorizer_timeout_is_not_converted_to_source_unknown() -> None:
    f = await ApprovalHistoryFixture.create()

    async def revoked(_: UUID) -> None:
        raise TimeoutError("authorization lookup failed")

    with pytest.raises(TimeoutError, match="authorization lookup"):
        await read(f, revoked)


@pytest.mark.parametrize(
    "change", ["namespace", "parent", "type", "queue", "gap", "changed", "truncated", "input"]
)
async def test_incomplete_or_unrelated_child_never_becomes_a_complete_source(change: str) -> None:
    f = await ApprovalHistoryFixture.create()
    if change == "namespace":
        f.child.description.namespace = "other"
    elif change == "parent":
        f.child.description.raw_description.workflow_execution_info.parent_execution.run_id = (
            "other"
        )
    elif change == "type":
        f.child.description.workflow_type = "OtherWorkflow"
    elif change == "queue":
        f.child.description.task_queue = "other-queue"
    elif change == "gap":
        f.child.events[2].event_id += 1
    elif change == "changed":
        f.child.after_history = lambda: setattr(f.child.description, "history_length", 1)
    elif change == "truncated":
        f.child.events.pop()
    else:
        f.child.events[0].workflow_execution_started_event_attributes.input.payloads[0].data += b" "
    result = await read(f, Authorizer())
    assert result.unverified_codes and not result.runs


async def test_unknown_child_type_is_an_explicit_gap_not_a_proved_absence() -> None:
    f = await ApprovalHistoryFixture.create()
    for event in f.parent.events:
        field = event.WhichOneof("attributes")
        if field and "child_workflow" in field:
            getattr(event, field).workflow_type.name = "FutureAgentWorkflow"
    result = await read(f, Authorizer())
    assert result.expected_child_count == 1
    assert result.unverified_codes == ("child_type_or_queue_unsupported",)
    assert not f.calls


async def test_missing_child_does_not_erase_another_child_original_violation() -> None:
    f = await ApprovalHistoryFixture.create()
    payload = f.child.events[0].workflow_execution_started_event_attributes.header.fields[
        "authorization"
    ]
    payload.metadata["encoding"] = b"json/plain"
    payload.data = json.dumps(_MARKER).encode()
    init = copy.deepcopy(initiated(f))
    begun = copy.deepcopy(
        next(
            e
            for e in f.parent.events
            if e.HasField("child_workflow_execution_started_event_attributes")
        )
    )
    end = copy.deepcopy(terminal(f))
    closing = f.parent.events.pop()
    first_id = closing.event_id
    for index, event in enumerate((init, begun, end)):
        event.event_id = first_id + index
        event.event_time.CopyFrom(closing.event_time)
        attr = getattr(event, event.WhichOneof("attributes"))
        attr.workflow_type.name = "FutureAgentWorkflow"
        if index == 0:
            attr.workflow_id = "future-child-not-supported"
        else:
            attr.initiated_event_id = first_id
            attr.workflow_execution.workflow_id = "future-child-not-supported"
            attr.workflow_execution.run_id = "future-physical-run"
            if index == 2:
                attr.started_event_id = first_id + 1
    closing.event_id += 3
    f.parent.events.extend((init, begun, end, closing))
    result = await read(f, Authorizer())
    assert result.expected_child_count == 2 and len(result.runs) == 1
    assert result.unverified_codes == ("child_type_or_queue_unsupported",)
    assert result.runs[0].observation.violation_codes
    assert _MARKER not in result.model_dump_json()


async def test_parent_digest_mismatch_never_requests_a_descendant() -> None:
    f = await ApprovalHistoryFixture.create()
    result = await observe_history_descendants(
        cast(Client, f),
        f.native.target,
        f.parent.events,
        history_checksum="f" * 64,
        authorize_child=Authorizer(),
    )
    assert result.unverified_codes == ("parent_history_binding_unavailable",)
    assert not result.runs and not f.calls


@pytest.mark.parametrize("kind", ["bytes", "events", "zero_bytes", "zero_events"])
async def test_remaining_parent_allowance_bounds_child_collection(kind: str) -> None:
    f = await ApprovalHistoryFixture.create()
    limits = {
        "max_history_bytes": history_hash(f.child.events)[1],
        "max_history_events": len(f.child.events),
    }
    key = "max_history_bytes" if "bytes" in kind else "max_history_events"
    limits[key] = 0 if kind.startswith("zero") else limits[key] - 1
    result = await observe_history_descendants(
        cast(Client, f),
        f.native.target,
        f.parent.events,
        history_checksum=history_hash(f.parent.events)[0],
        authorize_child=Authorizer(),
        **limits,
    )
    assert result.unverified_codes == ("child_history_bound_or_gap",)
    assert not result.runs
    if kind.startswith("zero"):
        assert not f.calls
    elif kind == "events":
        assert "child:history" not in f.calls


async def test_exact_remaining_parent_allowance_retains_original_child_observation() -> None:
    f = await ApprovalHistoryFixture.create()
    result = await observe_history_descendants(
        cast(Client, f),
        f.native.target,
        f.parent.events,
        history_checksum=history_hash(f.parent.events)[0],
        authorize_child=Authorizer(),
        max_history_bytes=history_hash(f.child.events)[1],
        max_history_events=len(f.child.events),
    )
    assert len(result.runs) == 1 and not result.unverified_codes


async def test_proved_failed_start_has_no_physical_child_to_fetch() -> None:
    f = await ApprovalHistoryFixture.create()
    init = initiated(f)
    end = terminal(f)
    attr = init.start_child_workflow_execution_initiated_event_attributes
    f.parent.events = [
        e
        for e in f.parent.events
        if not e.HasField("child_workflow_execution_started_event_attributes")
    ]
    end.event_type = EventType.EVENT_TYPE_START_CHILD_WORKFLOW_EXECUTION_FAILED
    end.start_child_workflow_execution_failed_event_attributes.CopyFrom(
        StartChildWorkflowExecutionFailedEventAttributes(
            initiated_event_id=init.event_id,
            workflow_id=attr.workflow_id,
            workflow_type=attr.workflow_type,
        )
    )
    result = await read(f, Authorizer())
    assert result.expected_child_count == 1 and not result.runs
    assert not result.unverified_codes and not f.calls


async def test_continue_as_new_cycle_keeps_observed_run_and_reports_gap() -> None:
    f = await ApprovalHistoryFixture.create()
    start = f.child.events[0].workflow_execution_started_event_attributes
    f.child.events[-1].event_type = EventType.EVENT_TYPE_WORKFLOW_EXECUTION_CONTINUED_AS_NEW
    f.child.events[-1].workflow_execution_continued_as_new_event_attributes.CopyFrom(
        WorkflowExecutionContinuedAsNewEventAttributes(
            new_execution_run_id=f.child.description.run_id,
            input=start.input,
        )
    )
    f.child.description.status = WorkflowExecutionStatus.CONTINUED_AS_NEW
    result = await read(f, Authorizer())
    assert len(result.runs) == 1
    assert result.unverified_codes == ("child_run_cycle_or_duplicate",)
    assert f.calls.count("child:history") == 1


async def test_source_rpc_error_and_cancellation_do_not_echo_error_text() -> None:
    f = await ApprovalHistoryFixture.create()
    f.child.error = ValueError(_MARKER)
    result = await read(f, Authorizer())
    assert result.unverified_codes == ("child_history_unavailable",)
    assert _MARKER not in result.model_dump_json()
    f.child.error = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await read(f, Authorizer())


async def test_exact_child_continue_as_new_is_followed_and_all_generations_observed() -> None:
    f = await ApprovalHistoryFixture.create()
    next_id = "software-exact-child-continuation"
    original_id = f.child.description.run_id
    second_events = copy.deepcopy(f.child.events)
    for event in second_events:
        event.event_time.FromDatetime(
            event.event_time.ToDatetime(tzinfo=UTC) + timedelta(seconds=1)
        )
    start = second_events[0].workflow_execution_started_event_attributes
    start.continued_execution_run_id = original_id
    start.original_execution_run_id = next_id
    second = HistoryPort(f, f.frame.child_workflow_id, next_id, "child-next", second_events)
    second.description.raw_description.CopyFrom(f.child.description.raw_description)
    end = terminal(f)
    end.child_workflow_execution_completed_event_attributes.workflow_execution.run_id = next_id
    end.event_time.FromDatetime(
        second_events[-1].event_time.ToDatetime(tzinfo=UTC) + timedelta(seconds=1)
    )
    f.child.events[-1].event_type = EventType.EVENT_TYPE_WORKFLOW_EXECUTION_CONTINUED_AS_NEW
    f.child.events[-1].workflow_execution_continued_as_new_event_attributes.CopyFrom(
        WorkflowExecutionContinuedAsNewEventAttributes(
            new_execution_run_id=next_id,
            input=start.input,
        )
    )
    f.child.description.status = WorkflowExecutionStatus.CONTINUED_AS_NEW

    class Port:
        namespace = f.namespace

        def get_workflow_handle(self, workflow_id: str, *, run_id: str) -> HistoryPort:
            assert workflow_id == f.frame.child_workflow_id
            assert run_id in {original_id, next_id}
            f.calls.append("handle")
            return f.child if run_id == original_id else second

    result = await read(f, Authorizer(), client=Port())
    assert not result.unverified_codes
    assert [r.run_id for r in result.runs] == [original_id, next_id]
    assert result.runs[1].previous_run_id == original_id
    assert all(r.observation.walk_complete for r in result.runs)
