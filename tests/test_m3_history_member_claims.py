"""Concrete protobuf members, typed originals and pure exact-set claim accounting.

Native run/process sources in the small protocol examples are explicit software
ports. The final test uses the actual persisted-original reader composition.
None of these examples is a live Task, database, model or whole-case privacy pass.
"""

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, Literal, cast
from uuid import UUID

import pytest
from gridcrew_application.evaluation_history_member_claims import (
    _carrier,
    _framework_semantic,
    _Original,
    _payload_claims,
    _semantic,
    observe_history_member_claims,
    reconcile_history_member_claims,
)
from gridcrew_application.evaluation_history_steps import (
    _matches_public_action,
    verified_step_names,
)
from gridcrew_contracts.evaluation_capabilities import HistoricalCapabilityActivity
from gridcrew_contracts.evaluation_deliveries import ObservedDeliveryResult
from gridcrew_contracts.evaluation_history_member_claims import (
    HistoryMemberClaim,
    HistoryMemberClaimsObservation,
    HistoryMemberClaimsSummary,
    HistoryRuntimeMemberSources,
    HistoryWorkerPoller,
)
from gridcrew_contracts.evaluation_history_members import NativeHistoryMemberInventory
from gridcrew_contracts.evaluation_native import EvaluationNativeRun
from gridcrew_contracts.execution import TaskWorkflowInput
from gridcrew_contracts.task_agent import TaskAgentStepRequest
from gridcrew_domain.assembly import payload_checksum
from gridcrew_temporal_workflows.activity_policy import activity_options
from gridcrew_temporal_workflows.evaluation_history_members import observe_history_members
from gridcrew_temporal_workflows.evaluation_history_wire import TemporalHistoryWire
from pydantic import ValidationError
from temporalio.api.common.v1 import ActivityType, Header, Memo, Payload, Payloads, RetryPolicy
from temporalio.api.enums.v1 import EventType, TaskQueueKind
from temporalio.api.history.v1 import (
    ActivityTaskScheduledEventAttributes,
    HistoryEvent,
    MarkerRecordedEventAttributes,
)

from tests.fixtures.m3_evaluation_deliveries import EvaluationDeliveryFixture
from tests.test_m3_history_members import checksum, observe, start, target
from tests.test_m3_history_registration_contents import example as original_registration


def protocol_example() -> tuple[
    NativeHistoryMemberInventory, EvaluationNativeRun, TaskWorkflowInput
]:
    original = TaskWorkflowInput(
        tenant_id=target().tenant_id,
        task_id=target().task_id,
        correlation_id=str(UUID(int=6)),
        trace_id=UUID(int=6).hex,
    )
    event = start(original.model_dump(mode="json"))
    inventory = observe([event])
    run = cast(
        EvaluationNativeRun,
        SimpleNamespace(
            target=target(),
            activities=(),
            first_run_id=target().run_id,
            started_at=datetime(2026, 10, 23, tzinfo=UTC),
            closed_at=datetime(2026, 10, 23, tzinfo=UTC),
        ),
    )
    return inventory, run, original


def claims_for_example() -> tuple[NativeHistoryMemberInventory, tuple[HistoryMemberClaim, ...]]:
    inventory, run, original = protocol_example()
    payload = next(member for member in inventory.members if member.kind == "payload")
    claims = {
        claim.member_id: claim
        for claim in _payload_claims(
            payload, inventory.members, _Original(original, "task_start", "a" * 64)
        )
    }
    for member in inventory.members:
        if member.member_id in claims:
            continue
        proof = _framework_semantic(
            member,
            run,
            inventory,
            None,
            wire=TemporalHistoryWire(),
        )
        assert proof is not None, (member.kind, member.descriptor)
        family, semantic, source = proof
        claims[member.member_id] = HistoryMemberClaim(
            member_id=member.member_id,
            value_checksum=member.value_checksum,
            source_family=family,
            source_checksum=source,
            semantic=semantic,
        )
    return inventory, tuple(claims.values())


@pytest.mark.parametrize(
    "slot",
    [
        "workflow_task_started",
        "workflow_task_completed",
        "activity_task_started",
        "workflow_task_scheduled",
    ],
)
@pytest.mark.parametrize("damage", [None, "queue", "kind", "identity", "version_or_sticky"])
def test_native_worker_fields_require_exact_independent_bindings(
    slot: str, damage: str | None
) -> None:
    _, run, _ = protocol_example()
    workflow_queue = "gridcrew.execution.workflow.v1"
    queue = "gridcrew.execution.tool.v1" if slot == "activity_task_started" else workflow_queue
    kind: Literal["activity", "workflow"] = (
        "activity" if slot == "activity_task_started" else "workflow"
    )
    worker = "test-worker"
    sticky = worker + "-c22869b73bdd46f98a23744159281fca"
    event = HistoryEvent(event_id=1, event_type=EventType.Value("EVENT_TYPE_" + slot.upper()))
    attrs = getattr(event, slot + "_event_attributes")
    if slot == "workflow_task_scheduled":
        attrs.task_queue.name, attrs.task_queue.normal_name = sticky, queue
        attrs.task_queue.kind = TaskQueueKind.TASK_QUEUE_KIND_STICKY
    else:
        attrs.identity = worker
        attrs.worker_version.build_id = "native-build"
        if kind == "activity":
            attrs.scheduled_event_id = 5
            run = cast(
                EvaluationNativeRun,
                SimpleNamespace(
                    **(
                        vars(run)
                        | {
                            "activities": (
                                SimpleNamespace(
                                    scheduled_event_id=5,
                                    task_queue=queue,
                                    activity_type="gridcrew.task.agent.execute_step.v1",
                                ),
                            )
                        }
                    )
                ),
            )
    poller = HistoryWorkerPoller(
        identity="other-worker" if damage == "identity" else worker,
        queue_type="activity"
        if damage == "kind" and kind == "workflow"
        else "workflow"
        if damage == "kind"
        else kind,
        task_queue="other-queue" if damage == "queue" else queue,
        build_id="other-build" if damage == "version_or_sticky" else "native-build",
    )
    source = HistoryRuntimeMemberSources(
        namespace=run.target.namespace,
        workflow_id=run.target.workflow_id,
        run_id=run.target.run_id,
        source_checksum="a" * 64,
        pollers=(poller,),
        sticky_queues=() if damage == "version_or_sticky" else (sticky,),
    )
    inventory = observe([event])
    selected = [
        m
        for m in inventory.members
        if m.kind == "scalar"
        and m.descriptor.endswith(
            ("WorkerVersionStamp.build_id", "TaskQueue.name", "TaskQueue.normal_name")
        )
    ]
    assert len(selected) == (2 if slot == "workflow_task_scheduled" else 1)
    for member in selected:
        assert _framework_semantic(
            member,
            run,
            inventory,
            source,
            wire=TemporalHistoryWire(),
        ) == (
            ("sdk_identity", "owned_runtime_identity", source.source_checksum)
            if damage is None
            else None
        )


def test_full_concrete_protocol_inventory_can_be_consumed_without_a_privacy_certificate() -> None:
    inventory, claims = claims_for_example()
    report = reconcile_history_member_claims(inventory, claims)
    assert report.status == "covered" and len(report.claims) == len(inventory.members)
    assert not report.unclaimed_member_ids and not report.unverified_codes
    assert report.full_history_privacy == "not_established"


@pytest.mark.parametrize("damage", ["missing", "duplicate", "unexpected", "hash"])
def test_each_member_requires_one_exact_claim_and_value_digest(damage: str) -> None:
    inventory, claims = claims_for_example()
    altered = list(claims)
    if damage == "missing":
        altered.pop()
    elif damage == "duplicate":
        altered.append(claims[0])
    elif damage == "unexpected":
        altered.append(claims[0].model_copy(update={"member_id": "f" * 64}))
    else:
        altered[0] = claims[0].model_copy(update={"value_checksum": "f" * 64})
    report = reconcile_history_member_claims(inventory, tuple(altered))
    assert report.status == "not_recheckable"
    assert any(
        (
            report.unclaimed_member_ids,
            report.duplicate_member_ids,
            report.unexpected_member_ids,
            report.mismatched_member_ids,
        )
    )


def test_known_violation_survives_missing_claims() -> None:
    inventory, claims = claims_for_example()
    report = reconcile_history_member_claims(
        inventory, claims[:-1], violation_codes=("private_business_text_in_history",)
    )
    assert report.status == "failed" and report.unclaimed_member_ids


@pytest.mark.parametrize(
    "keys,value",
    [
        (("step_key",), "task"),
        (("reason_code",), "synthetic-private-result"),
        (("arbitrary_number",), 1),
        (("content_summary", "customer_name"), "task"),
        (("rationale",), "task"),
        (("args", "reason_code"), "agent.decision.checked_candidate"),
        (("schema_key",), "synthetic-private-schema"),
    ],
)
def test_shape_and_independent_equality_do_not_authorize_arbitrary_semantics(
    keys: tuple[str, ...], value: Any
) -> None:
    assert _semantic(value, keys) is None


@pytest.mark.parametrize(
    "damage",
    [
        None,
        "arbitrary_name",
        "other_result",
        "other_kind",
        "missing_registration",
        "other_task",
        "version",
    ],
)
@pytest.mark.parametrize("public_name", ["verify_file", "verify"])
async def test_public_step_name_requires_its_capability_and_downloaded_result(
    monkeypatch: pytest.MonkeyPatch,
    damage: str | None,
    public_name: str,
) -> None:
    fixture = await EvaluationDeliveryFixture.create(monkeypatch, corpus=True)
    delivery = await fixture.collect()
    output = next(o for o in delivery.result_sources if o.kind == "file_verification")
    original = next(r for r in fixture.d.request.receipts if r.execution_id == output.result_id)
    key = "private-invoice-name" if damage == "arbitrary_name" else public_name
    receipt = original.model_copy(update={"step_key": key})
    step = next(s for s in fixture.d.request.plan.steps if s.capability == receipt.capability)
    step = step.model_copy(update={"step_key": key})
    request = TaskAgentStepRequest(decision=fixture.d.request.decision, step=step)
    if damage == "version":
        receipt = receipt.model_copy(
            update={
                "capability": receipt.capability.model_copy(
                    update={"version": receipt.capability.version + 1}
                )
            }
        )
    if damage in {"other_result", "other_kind"}:
        output = output.model_copy(
            update={"result_id": UUID(int=169)}
            if damage == "other_result"
            else {"kind": "document_citation"}
        )
    activity = HistoricalCapabilityActivity(
        run_id="test-run",
        activity_id="test-activity",
        scheduled_event_id=7,
        kind="step",
        state="completed",
        failure_code=None,
        registration_ids=() if damage == "missing_registration" else (UUID(int=888),),
        original_request=request,
        original_result=receipt,
    )
    capabilities = fixture.contents.capabilities.model_copy(
        update={"native_activities": (activity,)}
    )
    delivery = delivery.model_copy(
        update={
            "result_sources": (output,),
            **({"task_id": UUID(int=767)} if damage == "other_task" else {}),
        }
    )
    names = verified_step_names(capabilities, delivery)
    plan = fixture.d.request.plan.model_copy(update={"steps": (step,)})
    delivered = fixture.d.request.model_copy(update={"plan": plan, "receipts": (receipt,)})
    assert names.paths(request) == ({("step", "step_key")} if damage is None else set())
    assert names.paths(receipt) == ({("step_key",)} if damage is None else set())
    assert names.paths(delivered) == (
        {("plan", "steps", 0, "step_key"), ("receipts", 0, "step_key")} if damage is None else set()
    )
    assert not names.paths({"step": step.model_dump(mode="json")})


def test_explicit_v3_contract_is_fixed_metadata_but_future_versions_remain_unknown() -> None:
    assert _semantic("gridcrew.agent.acceptance-decision.v3", ("schema_key",)) == (
        "fixed_business_literal"
    )
    assert _semantic("gridcrew.agent.acceptance-decision.v4", ("schema_key",)) is None


async def test_numbered_action_requires_the_exact_file_at_its_original_source_index(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = await EvaluationDeliveryFixture.create(monkeypatch, corpus=True)
    delivery = await fixture.collect()
    output = next(value for value in delivery.result_sources if value.kind == "file_verification")
    decision = fixture.d.request.decision
    step = next(value for value in fixture.d.request.plan.steps if value.capability.kind == "skill")
    goal = decision.inputs.input_references[0]
    first = goal.model_copy(update={"artifact_id": UUID(int=701)})
    second = goal.model_copy(update={"artifact_id": UUID(int=702)})
    files = (goal, first, second)
    foreign_version = first.model_copy(update={"artifact_version": first.artifact_version + 1})
    for key, original_inputs, inspected, expected in (
        ("verify_0", files, first, True),
        ("verify_1", files, second, True),
        ("verify_0", files, second, False),
        ("verify_1", (goal, second, first), second, False),
        ("verify_0", files, foreign_version, False),
        ("verify_0", files, goal, False),
        ("verify_0", (goal, first, first), first, False),
        ("verify_0", (goal, first), first, False),
        ("verify_0", files, None, False),
        ("verify_01", files, second, False),
        ("invoice_0", files, first, False),
    ):
        inputs = decision.inputs.model_copy(update={"input_references": original_inputs})
        request = TaskAgentStepRequest(
            decision=decision.model_copy(update={"inputs": inputs}),
            step=step.model_copy(update={"step_key": key}),
        )
        observed = output.model_copy(update={"inspected_file": inspected})
        assert _matches_public_action(request, observed) is expected
    legacy = output.model_dump(exclude={"inspected_file"})
    assert "inspected_file" not in ObservedDeliveryResult.model_validate(legacy).model_dump()
    with pytest.raises(ValidationError):
        ObservedDeliveryResult.model_validate(
            {**legacy, "kind": "document_citation", "inspected_file": first}
        )


def test_equal_free_text_and_unapproved_keys_leave_raw_payload_unclaimed() -> None:
    value = {"reason_code": "synthetic-private-result", "task_id": str(target().task_id)}
    inventory = observe([start(value)])
    payload = next(member for member in inventory.members if member.kind == "payload")
    claims = _payload_claims(payload, inventory.members, _Original(value, "plan", "a" * 64))
    assert claims and payload.member_id not in {claim.member_id for claim in claims}
    data = next(
        member
        for member in inventory.members
        if member.kind == "scalar" and member.descriptor.endswith("Payload.data")
    )
    assert data.member_id not in {claim.member_id for claim in claims}


@pytest.mark.parametrize(
    "value",
    [
        "synthetic-private-business-note",
        "00000000-0000-0000-0000-000000000001",
        "a" * 64,
        17,
        False,
        0.25,
    ],
)
def test_equal_business_scalar_is_not_an_independently_owned_reference(value: Any) -> None:
    inventory = observe([start(value)])
    payload = next(member for member in inventory.members if member.kind == "payload")
    claims = _payload_claims(payload, inventory.members, _Original(value, "plan", "a" * 64))
    assert payload.member_id not in {claim.member_id for claim in claims}
    assert not any(claim.semantic == "typed_owned_reference" for claim in claims)


@pytest.mark.parametrize("encoding", ["json/plain", "binary/null"])
def test_independent_empty_return_still_has_explicit_allowed_semantics(encoding: str) -> None:
    event = start(None)
    event.workflow_execution_started_event_attributes.input.payloads[0].CopyFrom(
        Payload(
            metadata={"encoding": encoding.encode()},
            data=b"null" if encoding == "json/plain" else b"",
        )
    )
    inventory = observe([event])
    payload = next(member for member in inventory.members if member.kind == "payload")
    claims = _payload_claims(payload, inventory.members, _Original(None, "registration", "a" * 64))
    assert payload.member_id in {claim.member_id for claim in claims}


@pytest.mark.parametrize(
    "key",
    [
        "gridcrew_tenant_id",
        "gridcrew_task_id",
        "gridcrew_release_checksum",
        "gridcrew_input_digest",
    ],
)
@pytest.mark.parametrize("changed", [False, True])
def test_startup_memo_scalar_requires_the_exact_independent_target(key: str, changed: bool) -> None:
    _, run, original = protocol_example()
    expected = {
        "gridcrew_tenant_id": str(run.target.tenant_id),
        "gridcrew_task_id": str(run.target.task_id),
        "gridcrew_release_checksum": run.target.release_checksum,
        "gridcrew_input_digest": run.target.input_digest,
    }[key]
    event = start(original.model_dump(mode="json"))
    event.workflow_execution_started_event_attributes.memo.CopyFrom(
        Memo(
            fields={
                key: Payload(
                    metadata={"encoding": b"json/plain"},
                    data=json.dumps("synthetic-wrong-scope" if changed else expected).encode(),
                )
            }
        )
    )
    inventory = observe([event])
    payload = next(
        member
        for member in inventory.members
        if member.kind == "payload"
        and any((part.field_descriptor or "").endswith("Memo.fields") for part in member.path)
    )
    source = _carrier(
        run,
        inventory,
        payload,
        {},
        wire=TemporalHistoryWire(),
    )
    assert source is not None
    claims = _payload_claims(payload, inventory.members, source)
    assert (payload.member_id in {claim.member_id for claim in claims}) is not changed


def test_raw_worker_identity_needs_independent_owned_process_source() -> None:
    inventory, run, _ = protocol_example()
    event = start()
    event.workflow_execution_started_event_attributes.identity = "synthetic-worker-identity"
    inventory = observe([event])
    member = next(
        member
        for member in inventory.members
        if member.descriptor.endswith("EventAttributes.identity") and member.kind == "scalar"
    )
    assert (
        _framework_semantic(
            member,
            run,
            inventory,
            None,
            wire=TemporalHistoryWire(),
        )
        is None
    )
    runtime = HistoryRuntimeMemberSources(
        namespace=target().namespace,
        workflow_id=target().workflow_id,
        run_id=target().run_id,
        source_checksum="c" * 64,
        worker_identities=("synthetic-worker-identity",),
    )
    assert _framework_semantic(
        member,
        run,
        inventory,
        runtime,
        wire=TemporalHistoryWire(),
    ) == (
        "sdk_identity",
        "owned_runtime_identity",
        "c" * 64,
    )


@pytest.mark.parametrize(
    "patch",
    [
        "m2-s5-cancellation-compensation-v1",
        "m3-capability-isolated-tool-queue-v1",
        "synthetic-unregistered-patch",
    ],
)
def test_patch_payload_requires_a_literal_in_the_actual_installed_workflow(patch: str) -> None:
    _, run, _ = protocol_example()
    value = {"id": patch, "deprecated": False}
    event = HistoryEvent(
        event_id=1,
        event_type=EventType.EVENT_TYPE_MARKER_RECORDED,
        marker_recorded_event_attributes=MarkerRecordedEventAttributes(
            marker_name="core_patch",
            details={
                "patch-data": Payloads(
                    payloads=[
                        Payload(
                            metadata={"encoding": b"json/plain"},
                            data=json.dumps(value).encode(),
                        )
                    ]
                )
            },
        ),
    )
    inventory = observe([event])
    payload = next(member for member in inventory.members if member.kind == "payload")
    original = _carrier(
        run,
        inventory,
        payload,
        {},
        wire=TemporalHistoryWire(),
    )
    if patch == "synthetic-unregistered-patch":
        assert original is None
    else:
        assert original is not None and original.profile == "patch"
        claims = _payload_claims(payload, inventory.members, original)
        assert payload.member_id in {claim.member_id for claim in claims}


def test_read_and_delivery_profiles_only_classify_the_reviewed_values_and_fields() -> None:
    read = "gridcrew.task.parallel-reads.v1"
    assert _semantic(read, ("decision", "read_execution_profile")) == "fixed_business_literal"
    assert _semantic(read, ("content_summary", "read_execution_profile")) is None
    assert _semantic(read + "-extra", ("read_execution_profile",)) is None
    for n in (3, 4, 5):
        delivery = f"gridcrew.task.agent.delivery.v{n}"
        assert _semantic(delivery, ("content_summary", "profile")) == "fixed_business_literal"
        assert _semantic(delivery, ("profile",)) is None
    assert _semantic("gridcrew.task.agent.delivery.v6", ("content_summary", "profile")) is None


@pytest.mark.parametrize(
    "variation", ["original", "changed", "reordered", "missing", "wrong_activity"]
)
def test_retry_error_members_require_the_complete_scheduled_activity_policy(variation: str) -> None:
    name = "gridcrew.task.agent.execute_step.v1"
    codes = list(
        activity_options("verification", hardened=True)["retry_policy"].non_retryable_error_types
        or ()
    )
    if variation == "changed":
        codes[-1] = "Unreviewed"
    elif variation == "reordered":
        codes.reverse()
    elif variation == "missing":
        codes.pop()
    elif variation == "wrong_activity":
        name = "gridcrew.agent.cognitive.model_step.v1"
    event = HistoryEvent(
        event_id=1,
        event_type=EventType.EVENT_TYPE_ACTIVITY_TASK_SCHEDULED,
        activity_task_scheduled_event_attributes=ActivityTaskScheduledEventAttributes(
            activity_type=ActivityType(name=name),
            retry_policy=RetryPolicy(non_retryable_error_types=codes),
        ),
    )
    inventory = observe([event])
    run = cast(
        EvaluationNativeRun,
        SimpleNamespace(
            target=target(), activities=[SimpleNamespace(scheduled_event_id=1, activity_type=name)]
        ),
    )
    members = [
        m
        for m in inventory.members
        if m.kind == "scalar" and m.descriptor.endswith("non_retryable_error_types")
    ]
    assert len(members) == len(codes)
    for member in members:
        assert (
            _framework_semantic(
                member,
                run,
                inventory,
                None,
                wire=TemporalHistoryWire(),
            )
            is not None
        ) == (variation == "original")


@pytest.mark.parametrize("owned", [False, True])
def test_trace_header_needs_the_actual_owned_generated_parent_not_a_shape_only_match(
    owned: bool,
) -> None:
    _, run, _ = protocol_example()
    parent = "00-" + "1" * 32 + "-" + "2" * 16 + "-01"
    event = start()
    event.workflow_execution_started_event_attributes.header.CopyFrom(
        Header(
            fields={
                "_tracer-data": Payload(
                    metadata={"encoding": b"json/plain"},
                    data=json.dumps({"traceparent": parent}).encode(),
                ),
            }
        )
    )
    inventory = observe([event])
    payload = next(
        member
        for member in inventory.members
        if member.kind == "payload"
        and any((part.field_descriptor or "").endswith("Header.fields") for part in member.path)
    )
    runtime = HistoryRuntimeMemberSources(
        namespace=target().namespace,
        workflow_id=target().workflow_id,
        run_id=target().run_id,
        source_checksum="c" * 64,
        traceparents=(parent,) if owned else (),
    )
    original = _carrier(
        run,
        inventory,
        payload,
        {},
        runtime,
        wire=TemporalHistoryWire(),
    )
    if owned:
        assert original is not None
        claims = _payload_claims(payload, inventory.members, original)
        assert payload.member_id in {claim.member_id for claim in claims}
        assert all(claim.source_checksum == "c" * 64 for claim in claims)
    else:
        assert original is None


def test_compact_summary_retains_exact_consumption_hash_without_raw_members() -> None:
    inventory, claims = claims_for_example()
    report = HistoryMemberClaimsObservation(
        run_id=UUID(int=10),
        run_checksum="a" * 64,
        round_number=1,
        case_id="file_verify-N01",
        task_id=target().task_id,
        native_source_checksum="b" * 64,
        original_source_checksum="c" * 64,
        verifier_checksum="d" * 64,
        runs=(reconcile_history_member_claims(inventory, claims),),
        status="covered",
    )
    summary = report.summary()
    assert isinstance(summary, HistoryMemberClaimsSummary)
    assert summary.report_checksum == payload_checksum(report.model_dump(mode="json"))
    assert summary.claimed_members == summary.expected_members == len(inventory.members)
    assert summary.case_privacy == "not_established"
    assert not {"claims", "members", "value_base64"}.intersection(summary.model_dump())
    with pytest.raises(ValidationError):
        HistoryMemberClaimsSummary.model_validate(summary.model_dump() | {"missing_members": 1})
    with pytest.raises(ValidationError):
        HistoryMemberClaimsSummary.model_validate(
            summary.model_dump() | {"unverified_codes": ["synthetic-private-code"]}
        )


async def test_actual_original_reader_composition_binds_concrete_members_to_its_case(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture, _, events = await original_registration(monkeypatch)
    run = fixture.native.runs[0]
    run = run.model_copy(
        update={
            "history_checksum": checksum(events),
            "timing": run.timing.model_copy(update={"history_checksum": checksum(events)})
            if run.timing
            else None,
        }
    )
    fixture.native = fixture.native.model_copy(update={"runs": (run,)})
    sources = await fixture.collect()
    inventory = observe_history_members(
        events, target=run.target, history_checksum=checksum(events)
    )
    report = observe_history_member_claims(
        fixture.native,
        sources,
        (inventory,),
        wire=TemporalHistoryWire(),
    )
    assert report.runs and report.runs[0].claims
    assert report.status == "not_recheckable"  # Deliberate failure/unsupported carriers remain.
    assert report.runs[0].unclaimed_member_ids
    source_fields = {claim.source_family for claim in report.runs[0].claims}
    assert "registration" in source_fields
    other = inventory.model_copy(
        update={"owner": inventory.owner.model_copy(update={"run_id": "another-run"})}
    )
    result = observe_history_member_claims(
        fixture.native,
        sources,
        (other,),
        wire=TemporalHistoryWire(),
    )
    assert result.status == "not_recheckable" and not result.runs
    malformed = observe_history_member_claims(
        fixture.native,
        sources,
        (
            inventory.model_copy(
                update={"owner": inventory.owner.model_copy(update={"target_checksum": "f" * 64})}
            ),
        ),
        wire=TemporalHistoryWire(),
    )
    assert malformed.status == "not_recheckable"
    assert "native_member_inventory_invalid" in malformed.unverified_codes
