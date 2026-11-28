"""Actual source service/claim compiler over explicit authorized/native transport ports.

The original business rows use the real reader and declared SQL/IAM fixtures.
The native current-rights and raw-transport ports are explicit software ports;
there are no live Temporal, database, provider or original-runtime operations.
"""

import asyncio
from dataclasses import dataclass
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, AuthorizationSubject, InvalidMutation
from gridcrew_application import evaluation_history_member_sources as source_module
from gridcrew_application.evaluation_history_approval_members import observe_approval_members
from gridcrew_application.evaluation_history_failed_members import failed_members_verifier_checksum
from gridcrew_application.evaluation_history_member_sources import (
    EvaluationHistoryMemberSourceService,
)
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_application.evaluation_native_sources import EvaluationCaseNativeSourceService
from gridcrew_contracts.evaluation_history_boundary import (
    NativeHistoryDescendantRun,
    NativeHistoryDescendantSources,
    descendant_history_verifier_checksum,
)
from gridcrew_contracts.evaluation_history_member_claims import HistoryRuntimeMemberSources
from gridcrew_contracts.evaluation_history_member_sources import EvaluationCaseHistoryMemberSources
from gridcrew_contracts.evaluation_history_members import NativeHistoryMemberInventory
from gridcrew_contracts.evaluation_native import (
    EvaluationCaseNativeSources,
    EvaluationNativeRun,
    EvaluationNativeTarget,
    EvaluationNativeUnavailable,
)
from gridcrew_contracts.evaluation_preparations import EvaluationCasePreparationSources
from gridcrew_contracts.task_agent_approval import TaskAgentApprovalDocument
from gridcrew_contracts.task_agent_approval_round import agent_approval_workflow_input
from gridcrew_temporal_workflows.evaluation_history_boundary import observe_history_boundary
from gridcrew_temporal_workflows.evaluation_history_members import observe_history_members
from gridcrew_temporal_workflows.evaluation_history_wire import TemporalHistoryWire
from temporalio.api.common.v1 import Payload
from temporalio.api.enums.v1 import EventType
from temporalio.api.history.v1 import HistoryEvent
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.exceptions import CancelledError

from tests.fixtures.m3_approval_round import ApprovalRoundFixture
from tests.test_m3_history_members import checksum, target
from tests.test_m3_history_registration_contents import example


@dataclass
class Ports:
    subject: AuthorizationSubject
    native: EvaluationCaseNativeSources
    preparations: EvaluationCasePreparationSources
    events: list[HistoryEvent]
    current: AsyncMock
    targets: list[tuple[EvaluationNativeTarget, str, str]]
    after_raw: Any = None
    wrong_owner: bool = False

    async def read_members(
        self,
        target: EvaluationNativeTarget,
        *,
        expected_history_checksum: str,
        workflow_type: str = "DigitalEmployeeTaskWorkflow",
    ) -> NativeHistoryMemberInventory:
        self.targets.append((target, expected_history_checksum, workflow_type))
        returned_target = (
            target.model_copy(update={"workflow_id": "foreign-workflow"})
            if self.wrong_owner
            else target
        )
        inventory = observe_history_members(
            self.events, target=returned_target, history_checksum=expected_history_checksum
        )
        if self.after_raw is not None:
            self.after_raw()
        return inventory

    def service(self) -> EvaluationHistoryMemberSourceService:
        return EvaluationHistoryMemberSourceService(
            cast(EvaluationCaseNativeSourceService, SimpleNamespace(read_case=self.current)),
            self,
            wire=TemporalHistoryWire(),
        )


async def ports(monkeypatch: pytest.MonkeyPatch) -> Ports:
    fixture, _, events = await example(monkeypatch)
    run = fixture.native.runs[0]
    digest = checksum(events)
    run = run.model_copy(
        update={
            "history_checksum": digest,
            "timing": run.timing.model_copy(update={"history_checksum": digest})
            if run.timing
            else None,
        }
    )
    fixture.native = fixture.native.model_copy(update={"runs": (run,)})
    preparations = await fixture.collect()
    return Ports(
        fixture.subject,
        fixture.native,
        preparations,
        events,
        AsyncMock(return_value=fixture.native),
        [],
    )


async def test_approval_history_uses_exact_parent_and_original_prepared_payload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await ApprovalRoundFixture.create(monkeypatch, prepare_subject=False)
    f.request = f.request.model_copy(update={"correlation_id": str(uuid4())})
    reference = await f.subject_preparer.prepare(f.request)
    document = TaskAgentApprovalDocument.model_validate(
        f.subject_operations[reference.operation_id].external_receipt
    )
    frame = agent_approval_workflow_input(document, reference)
    parent_target = target().model_copy(
        update=dict(
            tenant_id=frame.tenant_id,
            task_id=frame.task_id,
            execution_principal_id=frame.execution_principal_id,
            namespace=frame.parent.namespace,
            workflow_id=frame.parent.workflow_id,
            run_id=frame.parent.run_id,
            workflow_build_id=frame.parent.workflow_build_id,
            run_generation=frame.parent.run_generation,
        )
    )
    child_target = parent_target.model_copy(
        update={"workflow_id": frame.child_workflow_id, "run_id": str(uuid4())}
    )
    initiated = HistoryEvent(
        event_id=2, event_type=EventType.EVENT_TYPE_START_CHILD_WORKFLOW_EXECUTION_INITIATED
    )
    link = initiated.start_child_workflow_execution_initiated_event_attributes
    link.workflow_id = frame.child_workflow_id
    link.workflow_type.name, link.task_queue.name = (
        "HumanApprovalWorkflow",
        "gridcrew.execution.workflow.v1",
    )
    (original,) = pydantic_data_converter.payload_converter.to_payloads([frame])
    link.input.payloads.append(original)
    link.namespace, link.namespace_id = parent_target.namespace, str(uuid4())
    trace = f"00-{uuid4().hex}-0123456789abcdef-01"
    link.header.fields["_tracer-data"].CopyFrom(
        pydantic_data_converter.payload_converter.to_payloads([{"traceparent": trace}])[0]
    )
    root_start = HistoryEvent(
        event_id=1, event_type=EventType.EVENT_TYPE_WORKFLOW_EXECUTION_STARTED
    )
    root_start.workflow_execution_started_event_attributes.workflow_type.name = (
        frame.parent.workflow_type
    )
    root_cancel = HistoryEvent(
        event_id=3,
        event_type=EventType.EVENT_TYPE_REQUEST_CANCEL_EXTERNAL_WORKFLOW_EXECUTION_INITIATED,
    )
    request = root_cancel.request_cancel_external_workflow_execution_initiated_event_attributes
    destination = request.workflow_execution
    destination.workflow_id, destination.run_id = child_target.workflow_id, child_target.run_id
    parents = [root_start, initiated, root_cancel]
    parent = observe_history_members(
        parents, target=parent_target, history_checksum=checksum(parents)
    )
    root = cast(
        EvaluationNativeRun,
        SimpleNamespace(
            target=parent_target,
            history_checksum=parent.history_checksum,
            descendant_histories=None,
        ),
    )
    started = HistoryEvent(event_id=1, event_type=EventType.EVENT_TYPE_WORKFLOW_EXECUTION_STARTED)
    start = started.workflow_execution_started_event_attributes
    start.workflow_type.CopyFrom(link.workflow_type)
    start.task_queue.CopyFrom(link.task_queue)
    start.parent_workflow_namespace, start.parent_initiated_event_id = parent_target.namespace, 2
    start.parent_workflow_execution.workflow_id, start.parent_workflow_execution.run_id = (
        parent_target.workflow_id,
        parent_target.run_id,
    )
    start.input.CopyFrom(link.input)
    start.header.CopyFrom(link.header)
    start.root_workflow_execution.CopyFrom(start.parent_workflow_execution)
    start.parent_workflow_namespace_id = link.namespace_id
    scheduled = HistoryEvent(event_id=2, event_type=EventType.EVENT_TYPE_ACTIVITY_TASK_SCHEDULED)
    activity = scheduled.activity_task_scheduled_event_attributes
    activity.activity_id, activity.activity_type.name, activity.task_queue.name = (
        "1",
        "gridcrew.execution.approval.begin.v1",
        "gridcrew.execution.control.v1",
    )
    activity.input.CopyFrom(link.input)
    completed = HistoryEvent(event_id=3, event_type=EventType.EVENT_TYPE_ACTIVITY_TASK_COMPLETED)
    completed.activity_task_completed_event_attributes.scheduled_event_id = 2
    completed.activity_task_completed_event_attributes.result.CopyFrom(link.input)
    queue = HistoryEvent(event_id=4, event_type=EventType.EVENT_TYPE_WORKFLOW_TASK_SCHEDULED)
    queue.workflow_task_scheduled_event_attributes.attempt = 1
    tick = HistoryEvent(event_id=5, event_type=EventType.EVENT_TYPE_WORKFLOW_TASK_STARTED)
    tick.workflow_task_started_event_attributes.scheduled_event_id = 4
    tick.event_time.FromDatetime(frame.deadline_at - timedelta(seconds=900))
    command = HistoryEvent(event_id=6, event_type=EventType.EVENT_TYPE_WORKFLOW_TASK_COMPLETED)
    command.workflow_task_completed_event_attributes.started_event_id = 5
    timer = HistoryEvent(event_id=7, event_type=EventType.EVENT_TYPE_TIMER_STARTED)
    timer.timer_started_event_attributes.workflow_task_completed_event_id = 6
    timer.timer_started_event_attributes.timer_id = "1"
    timer.timer_started_event_attributes.start_to_fire_timeout.FromSeconds(900)
    withdrawn = HistoryEvent(
        event_id=8, event_type=EventType.EVENT_TYPE_WORKFLOW_EXECUTION_CANCEL_REQUESTED
    )
    cancel = withdrawn.workflow_execution_cancel_requested_event_attributes
    cancel.external_initiated_event_id, cancel.identity = 3, "history-service"
    cancel.external_workflow_execution.CopyFrom(start.parent_workflow_execution)
    stopped = HistoryEvent(event_id=9, event_type=EventType.EVENT_TYPE_TIMER_CANCELED)
    (
        stopped.timer_canceled_event_attributes.started_event_id,
        stopped.timer_canceled_event_attributes.timer_id,
    ) = 7, "1"
    events = [started, scheduled, completed, queue, tick, command, timer, withdrawn, stopped]
    sender = HistoryRuntimeMemberSources(
        namespace=parent_target.namespace,
        workflow_id=parent_target.workflow_id,
        run_id=parent_target.run_id,
        source_checksum="d" * 64,
        traceparents=(trace,),
    )

    def reconcile(events: list[HistoryEvent], preparation: Any) -> Any:
        digest = checksum(events)
        child = NativeHistoryDescendantRun(
            namespace=child_target.namespace,
            workflow_id=child_target.workflow_id,
            run_id=child_target.run_id,
            parent_workflow_id=parent_target.workflow_id,
            parent_run_id=parent_target.run_id,
            initiated_event_id=2,
            previous_run_id=None,
            status="completed",
            observation=observe_history_boundary(events, history_checksum=digest),
        )
        inventory = observe_history_members(events, target=child_target, history_checksum=digest)
        return observe_approval_members(
            root,
            child,
            parent,
            inventory,
            preparation,
            None,
            sender,
            wire=TemporalHistoryWire(),
        )

    report = reconcile(events, frame)
    assert not report.violation_codes
    assert any(c.source_checksum == sender.source_checksum for c in report.claims)
    assert any(c.semantic == "governed_deadline" for c in report.claims)
    assert any(
        c.source_family == "control" and c.source_checksum == root.history_checksum
        for c in report.claims
    )
    original_claims = [c for c in report.claims if c.source_family == "preparation"]
    assert len(original_claims) > 3 and {c.source_checksum for c in original_claims} == {
        reference.document_checksum
    }
    assert not reconcile(events, None).claims
    timer.timer_started_event_attributes.start_to_fire_timeout.FromSeconds(901)
    assert not any(c.semantic == "governed_deadline" for c in reconcile(events, frame).claims)
    timer.timer_started_event_attributes.start_to_fire_timeout.FromSeconds(900)
    before = {c.member_id for c in report.claims if c.source_family == "control"}
    cancel.external_initiated_event_id = 1
    assert len(before - {c.member_id for c in reconcile(events, frame).claims}) >= 3
    cancel.external_initiated_event_id = 3
    with pytest.raises(InvalidMutation, match="original preparation"):
        reconcile(events, frame.model_copy(update={"task_id": uuid4()}))
    activity.input.payloads[0].metadata["unexpected"] = b"changed"
    altered = reconcile(events, frame)
    assert "independent_original_content_differs" in altered.violation_codes
    assert len([c for c in altered.claims if c.source_family == "preparation"]) < len(
        original_claims
    )


async def test_real_private_read_produces_only_bounded_source_and_claim_summaries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    p = await ports(monkeypatch)
    result = await p.service().read(p.subject, p.native, p.preparations)
    assert isinstance(result, EvaluationCaseHistoryMemberSources)
    assert len(result.inventories) == result.claims.run_count == 1
    assert result.claims.expected_members == result.inventories[0].member_count
    assert result.claims.status == "not_recheckable"
    assert result.case_privacy == "not_established"
    assert p.current.await_count == 2 and len(p.targets) == 1
    for call in p.current.await_args_list:
        assert call.args == (p.subject, p.native.run_id, p.native.round_number, p.native.case_id)
    target, expected, workflow_type = p.targets[0]
    assert target == p.native.runs[0].target
    assert expected == p.native.runs[0].history_checksum
    assert workflow_type == "DigitalEmployeeTaskWorkflow"
    wire = result.model_dump_json()
    assert all(
        private not in wire
        for private in ("value_base64", "raw_event_base64", '"members":', '"claims":[')
    )


async def test_archived_member_profile_requires_the_same_real_code_and_case(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    p = await ports(monkeypatch)
    observed = await p.service().read(p.subject, p.native, p.preparations)
    claim = observed.claims.model_copy(
        update={
            "status": "covered",
            "verifier_checksum": failed_members_verifier_checksum(),
        }
    )
    assert source_module._archived_member_profile(claim, p.native)
    for change, message in (
        ({"verifier_checksum": "0" * 64}, "exact installed verifier"),
        ({"task_id": uuid4()}, "covered original case"),
        ({"status": "not_recheckable"}, "covered original case"),
    ):
        with pytest.raises(InvalidMutation, match=message):
            source_module._archived_member_profile(claim.model_copy(update=change), p.native)


@pytest.mark.parametrize("phase", ["before", "after"])
async def test_current_native_scope_and_approval_read_revocation_prevent_any_receipt(
    monkeypatch: pytest.MonkeyPatch,
    phase: str,
) -> None:
    p = await ports(monkeypatch)
    error = AuthorizationDenied("synthetic-current-native-read-revoked")
    p.current.side_effect = [error] if phase == "before" else [p.native, error]
    with pytest.raises(AuthorizationDenied) as observed:
        await p.service().read(p.subject, p.native, p.preparations)
    assert observed.value is error
    assert len(p.targets) == (0 if phase == "before" else 1)


@pytest.mark.parametrize("phase", ["before", "after"])
async def test_changed_original_case_is_not_followed_or_returned(
    monkeypatch: pytest.MonkeyPatch,
    phase: str,
) -> None:
    p = await ports(monkeypatch)
    altered = p.native.model_copy(update={"run_checksum": "e" * 64})
    assert altered.run_checksum != p.native.run_checksum
    p.current.side_effect = [altered] if phase == "before" else [p.native, altered]
    with pytest.raises(EvaluationNativeUnavailable, match="member_original_changed"):
        await p.service().read(p.subject, p.native, p.preparations)
    assert len(p.targets) == (0 if phase == "before" else 1)


async def test_foreign_raw_history_owner_never_becomes_a_summary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    p = await ports(monkeypatch)
    p.wrong_owner = True
    with pytest.raises(EvaluationNativeUnavailable, match="member_source_changed"):
        await p.service().read(p.subject, p.native, p.preparations)
    assert len(p.targets) == 1


async def test_current_implementation_pin_is_rechecked_after_complete_raw_io(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    p = await ports(monkeypatch)
    current_pin = [source_module.history_member_sources_verifier_checksum()]
    monkeypatch.setattr(
        source_module, "history_member_sources_verifier_checksum", lambda: current_pin[0]
    )
    p.after_raw = lambda: current_pin.__setitem__(0, "f" * 64)
    with pytest.raises(InvalidMutation, match="implementation changed"):
        await p.service().read(p.subject, p.native, p.preparations)
    assert len(p.targets) == 1 and p.current.await_count == 2


@pytest.mark.parametrize("error", [asyncio.CancelledError(), CancelledError()])
async def test_both_cancellation_objects_escape_without_being_downgraded_to_coverage_gap(
    monkeypatch: pytest.MonkeyPatch,
    error: BaseException,
) -> None:
    p = await ports(monkeypatch)
    p.current.side_effect = error
    with pytest.raises(type(error)) as observed:
        await p.service().read(p.subject, p.native, p.preparations)
    assert observed.value is error and not p.targets


def descendants(p: Ports, *, missing: bool) -> None:
    root = p.native.runs[0]
    value = NativeHistoryDescendantSources(
        parent_history_checksum=root.history_checksum,
        verifier_checksum=descendant_history_verifier_checksum(),
        expected_children_checksum="a" * 64,
        expected_child_count=1,
        runs=()
        if missing
        else (
            NativeHistoryDescendantRun(
                namespace=root.target.namespace,
                workflow_id="approval-original",
                run_id="approval-run",
                parent_workflow_id=root.target.workflow_id,
                parent_run_id=root.target.run_id,
                initiated_event_id=1,
                previous_run_id=None,
                status="completed",
                observation=observe_history_boundary(p.events, history_checksum=checksum(p.events)),
            ),
        ),
        unverified_codes=("child_collection_timeout",) if missing else (),
    )
    p.native = p.native.model_copy(
        update={"runs": (root.model_copy(update={"descendant_histories": value}),)}
    )
    p.preparations = p.preparations.model_copy(
        update={"native_source_checksum": native_model_source_checksum(p.native)}
    )
    p.current.return_value = p.native


async def test_every_known_child_is_read_with_same_task_scope_and_counted_as_unclaimed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    p = await ports(monkeypatch)
    descendants(p, missing=False)
    result = await p.service().read(p.subject, p.native, p.preparations)
    assert len(p.targets) == len(result.inventories) == result.claims.run_count == 2
    root, child = (target for target, _, _ in p.targets)
    assert (child.tenant_id, child.task_id, child.organization_id, child.workspace_id) == (
        root.tenant_id,
        root.task_id,
        root.organization_id,
        root.workspace_id,
    )
    assert (child.workflow_id, child.run_id) == ("approval-original", "approval-run")
    assert p.targets[1][2] == "HumanApprovalWorkflow"
    assert result.claims.status == "not_recheckable"
    assert result.claims.missing_members >= result.inventories[1].member_count


async def test_missing_child_never_discards_a_known_root_credential_violation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    p = await ports(monkeypatch)
    p.events[0].workflow_execution_started_event_attributes.header.fields["authorization"].CopyFrom(
        Payload(metadata={"encoding": b"json/plain"}, data=b'"Bearer syntheticcredentialvalue"')
    )
    run = p.native.runs[0]
    digest = checksum(p.events)
    p.native = p.native.model_copy(
        update={
            "runs": (
                run.model_copy(
                    update={
                        "history_checksum": digest,
                        "history_bytes": sum(event.ByteSize() for event in p.events),
                        "timing": run.timing.model_copy(update={"history_checksum": digest})
                        if run.timing
                        else None,
                    }
                ),
            )
        }
    )
    descendants(p, missing=True)
    result = await p.service().read(p.subject, p.native, p.preparations)
    assert len(p.targets) == 1
    assert result.claims.status == "failed"
    assert "native_member_violation" in result.claims.violation_codes
    assert "native_run_member_inventory_differs" in result.claims.unverified_codes
    assert "syntheticcredentialvalue" not in result.model_dump_json()
