"""Concrete protobuf members, typed originals and pure exact-set claim accounting.

Native run/process sources in the small protocol examples are explicit software
ports. The final test uses the actual persisted-original reader composition.
None of these examples is a live Task, database, model or whole-case privacy pass.
"""

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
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
from gridcrew_contracts.evaluation_history_member_claims import (
    HistoryMemberClaim,
    HistoryMemberClaimsObservation,
    HistoryMemberClaimsSummary,
    HistoryRuntimeMemberSources,
)
from gridcrew_contracts.evaluation_history_members import NativeHistoryMemberInventory
from gridcrew_contracts.evaluation_native import EvaluationNativeRun
from gridcrew_contracts.execution import TaskWorkflowInput
from gridcrew_domain.assembly import payload_checksum
from gridcrew_temporal_workflows.evaluation_history_members import observe_history_members
from pydantic import ValidationError
from temporalio.api.common.v1 import Header, Memo, Payload, Payloads
from temporalio.api.enums.v1 import EventType
from temporalio.api.history.v1 import HistoryEvent, MarkerRecordedEventAttributes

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
        proof = _framework_semantic(member, run, inventory, None)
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


def test_explicit_v3_contract_is_fixed_metadata_but_future_versions_remain_unknown() -> None:
    assert _semantic("gridcrew.agent.acceptance-decision.v3", ("schema_key",)) == (
        "fixed_business_literal"
    )
    assert _semantic("gridcrew.agent.acceptance-decision.v4", ("schema_key",)) is None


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
    source = _carrier(run, inventory, payload, {})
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
    assert _framework_semantic(member, run, inventory, None) is None
    runtime = HistoryRuntimeMemberSources(
        namespace=target().namespace,
        workflow_id=target().workflow_id,
        run_id=target().run_id,
        source_checksum="c" * 64,
        worker_identities=("synthetic-worker-identity",),
    )
    assert _framework_semantic(member, run, inventory, runtime) == (
        "sdk_identity",
        "owned_runtime_identity",
        "c" * 64,
    )


@pytest.mark.parametrize(
    "patch", ["m2-s5-cancellation-compensation-v1", "synthetic-unregistered-patch"]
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
    original = _carrier(run, inventory, payload, {})
    if patch == "synthetic-unregistered-patch":
        assert original is None
    else:
        assert original is not None and original.profile == "patch"
        claims = _payload_claims(payload, inventory.members, original)
        assert payload.member_id in {claim.member_id for claim in claims}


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
    original = _carrier(run, inventory, payload, {}, runtime)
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
    report = observe_history_member_claims(fixture.native, sources, (inventory,))
    assert report.runs and report.runs[0].claims
    assert report.status == "not_recheckable"  # Deliberate failure/unsupported carriers remain.
    assert report.runs[0].unclaimed_member_ids
    source_fields = {claim.source_family for claim in report.runs[0].claims}
    assert "registration" in source_fields
    other = inventory.model_copy(
        update={"owner": inventory.owner.model_copy(update={"run_id": "another-run"})}
    )
    result = observe_history_member_claims(fixture.native, sources, (other,))
    assert result.status == "not_recheckable" and not result.runs
    malformed = observe_history_member_claims(
        fixture.native,
        sources,
        (
            inventory.model_copy(
                update={"owner": inventory.owner.model_copy(update={"target_checksum": "f" * 64})}
            ),
        ),
    )
    assert malformed.status == "not_recheckable"
    assert "native_member_inventory_invalid" in malformed.unverified_codes
