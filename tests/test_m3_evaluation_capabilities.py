"""Capability/dispatch inventory checks with explicit SQL/native/decision metadata doubles."""

import asyncio
from copy import copy
from dataclasses import replace
from typing import cast
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_application.evaluation_capability_sources import EvaluationCaseCapabilitySourceService
from gridcrew_application.evaluation_native_sources import EvaluationCaseNativeSourceService
from gridcrew_contracts.evaluation_native import NativeStepFact
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.capability_attempt_models import SkillAttempt, ToolCallAttempt
from gridcrew_persistence.capability_models import SkillRun
from gridcrew_persistence.capability_result_models import ToolCallResult
from gridcrew_persistence.document_transport_models import DocumentTransportRecord
from gridcrew_persistence.file_tool_dispatch_models import FileToolDispatchRecord
from gridcrew_persistence.models import Evidence

from tests.fixtures.m3_evaluation_capabilities import EvaluationCapabilityFixture
from tests.test_m3_evaluation_model_service import NativeDouble


@pytest.mark.parametrize("kind", ["tool_send_authorization_v1", "file_tool_read_authorization_v1"])
async def test_tool_authorization_sidecar_cannot_be_orphaned_from_dispatch_inventory(
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    f = await EvaluationCapabilityFixture.create(monkeypatch, document=True)
    f.rows[Evidence] = [
        Evidence(
            id=uuid4(),
            tenant_id=f.task.tenant_id,
            source_kind=kind,
            verification_details={"task_id": str(f.task.id)},
        )
    ]
    with pytest.raises(InvalidMutation, match="no original file or document dispatch"):
        await f.reader.read(f.base.collector, f.native)


@pytest.mark.parametrize("document", [False, True])
async def test_authorization_inventory_includes_dispatch_with_no_recorded_result(
    monkeypatch: pytest.MonkeyPatch,
    document: bool,
) -> None:
    from unittest.mock import AsyncMock
    from uuid import uuid5

    from gridcrew_persistence.evaluation_capability_sources import _rows
    from gridcrew_persistence.evaluation_model_sources import _EvidenceReads
    from gridcrew_persistence.model_observation_documents import ModelSourceBlobs
    from sqlalchemy.ext.asyncio import AsyncSession

    f = await EvaluationCapabilityFixture.create(monkeypatch, document=document)
    original = await f.reader.read(f.base.collector, f.native)
    rows = await _rows(cast(AsyncSession, f), f.task.tenant_id, f.task.id)
    doc = (rows.documents if document else rows.files)[0]
    sidecar = Evidence(id=uuid5(doc.id, "send-authorization"))
    rows = replace(rows, authorizations=(sidecar,), transports=(), tool_results=())
    registrations = {
        r.registration_id: r.model_copy(update={"results": ()}) for r in original.registrations
    }
    # Explicit byte-reader spy tests inventory coverage only; separate production
    # writer/reader tests establish authorization semantics. No permit is fabricated.
    observed = AsyncMock(return_value=None)
    monkeypatch.setattr(
        "gridcrew_persistence.evaluation_capability_sources."
        + (
            "historical_document_tool_authorization"
            if document
            else "historical_file_tool_authorization"
        ),
        observed,
    )
    f.reader._authorization_blobs = cast(ModelSourceBlobs, object())
    result = await f.reader._dispatches(
        f.native,
        rows,
        registrations,
        _EvidenceReads(f.artifacts, f.base.collector),
        f.base.collector,
    )
    observed.assert_awaited_once()
    assert observed.call_args.args[5] is sidecar
    assert result[0].observation == "not_recorded" and result[0].authorization is None


@pytest.mark.parametrize("document", [False, True])
async def test_inventory_distinguishes_admission_dispatch_and_unverified_output_bytes(
    monkeypatch: pytest.MonkeyPatch, document: bool
) -> None:
    f = await EvaluationCapabilityFixture.create(monkeypatch, document=document)
    before = f.base.native_checks
    result = await f.reader.read(f.base.collector, f.native)
    assert result.assessment == "not_scored"
    assert len(result.registrations) == 2 and len(result.dispatches) == 1
    assert result.reserved_tool_operations == 1 and not result.exceeds_task_tool_limit
    assert all(r.results[0].byte_verification == "not_verified" for r in result.registrations)
    tool = next(r for r in result.registrations if r.kind == "tool_call")
    assert tool.attempts[0].dispatch_status == "authorized"
    assert result.dispatches[0].observation == "metadata_only"
    assert result.dispatches[0].service_journal_verification == "not_verified"
    assert f.base.native_checks == before
    text = result.model_dump_json()
    for forbidden in ("credential_ref", "owner_token", "object_key", "content_base64", "base_url"):
        assert forbidden not in text
    assert all(q._for_update_arg is None for q in f.queries)


@pytest.mark.parametrize(
    "action",
    ["task:read", "execution:read", "skill:read", "tool:read", "artifact:read", "evidence:read"],
)
async def test_every_current_scoped_read_action_is_required(
    monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    f = await EvaluationCapabilityFixture.create(monkeypatch)
    f.denied.add(action)
    with pytest.raises(AuthorizationDenied):
        await f.reader.read(f.base.collector, f.native)


@pytest.mark.parametrize(
    "field",
    [
        "tenant_id",
        "task_id",
        "release_id",
        "workspace_id",
        "decision_evidence_id",
        "capability_id",
        "created_by",
        "id",
    ],
)
async def test_registration_headers_cannot_override_original_decision_or_scope(
    monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    f = await EvaluationCapabilityFixture.create(monkeypatch)
    setattr(f.rows[SkillRun][0], field, uuid4())
    with pytest.raises(InvalidMutation):
        await f.reader.read(f.base.collector, f.native)


@pytest.mark.parametrize(
    "field,value",
    [
        ("number", 2),
        ("native_attempt", 2),
        ("checksum", "b" * 64),
        ("native_activity_id", "another-activity"),
        ("admitted_by", None),
    ],
)
async def test_attempt_needs_the_original_native_and_owner_identity(
    monkeypatch: pytest.MonkeyPatch, field: str, value: object
) -> None:
    f = await EvaluationCapabilityFixture.create(monkeypatch)
    setattr(f.rows[ToolCallAttempt][0], field, uuid4() if value is None else value)
    with pytest.raises(InvalidMutation):
        await f.reader.read(f.base.collector, f.native)


async def test_nested_attempt_cannot_lose_its_admitted_skill_parent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationCapabilityFixture.create(monkeypatch)
    f.rows[ToolCallAttempt][0].parent_skill_attempt_id = uuid4()
    with pytest.raises(InvalidMutation, match="parent"):
        await f.reader.read(f.base.collector, f.native)


@pytest.mark.parametrize(
    "field", ["parameter_checksum", "implementation_digest", "request_checksum"]
)
async def test_rehashed_dispatch_still_requires_original_registration_and_handler(
    monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    f = await EvaluationCapabilityFixture.create(monkeypatch)
    row = f.rows[FileToolDispatchRecord][0]
    row.body = {**row.body, field: "b" * 64}
    row.checksum = payload_checksum(row.body)
    with pytest.raises(InvalidMutation):
        await f.reader.read(f.base.collector, f.native)


async def test_recorded_result_without_dispatch_remains_an_explicit_missing_fact(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationCapabilityFixture.create(monkeypatch)
    f.rows[FileToolDispatchRecord] = []
    result = await f.reader.read(f.base.collector, f.native)
    tool = next(r for r in result.registrations if r.kind == "tool_call")
    assert tool.attempts[0].dispatch_status == "missing_for_recorded_result"
    assert result.reserved_tool_operations == 1 and result.dispatches == ()


@pytest.mark.parametrize(
    "field", ["request_checksum", "implementation_digest", "output_schema_checksum"]
)
async def test_result_self_hash_is_insufficient_without_its_original_source(
    monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    f = await EvaluationCapabilityFixture.create(monkeypatch)
    row = f.rows[ToolCallResult][0]
    row.body = {**row.body, field: "b" * 64}
    row.checksum = payload_checksum(row.body)
    with pytest.raises(InvalidMutation):
        await f.reader.read(f.base.collector, f.native)


async def test_native_receipt_cannot_point_to_another_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationCapabilityFixture.create(monkeypatch)
    run, activity = f.native.runs[0], f.native.runs[0].activities[1]
    assert isinstance(activity.fact, NativeStepFact) and activity.fact.result is not None
    receipt = activity.fact.result.model_copy(update={"evidence_checksum": "b" * 64})
    fact = activity.fact.model_copy(update={"result": receipt})
    f.native = f.native.model_copy(
        update={
            "runs": (
                run.model_copy(
                    update={
                        "activities": (
                            run.activities[0],
                            activity.model_copy(update={"fact": fact}),
                        )
                    }
                ),
            )
        }
    )
    with pytest.raises(InvalidMutation, match="receipt"):
        await f.reader.read(f.base.collector, f.native)


async def test_orphan_transport_is_not_silently_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    f = await EvaluationCapabilityFixture.create(monkeypatch, document=True)
    f.rows[DocumentTransportRecord][0].dispatch_id = uuid4()
    with pytest.raises(InvalidMutation):
        await f.reader.read(f.base.collector, f.native)


async def test_source_mutation_during_evidence_reads_is_detected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationCapabilityFixture.create(monkeypatch)

    def mutate(kind: str, _: int) -> None:
        if kind == "evidence":
            f.rows[SkillAttempt][0].admitted_by = uuid4()

    f.on_read = mutate
    with pytest.raises(InvalidMutation, match="rows changed"):
        await f.reader.read(f.base.collector, f.native)


async def test_revoked_evidence_read_after_io_is_not_model_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationCapabilityFixture.create(monkeypatch)

    def revoke(kind: str, number: int) -> None:
        if kind == "evidence" and number == 2:
            f.denied.add("evidence:read")

    f.on_read = revoke
    with pytest.raises(AuthorizationDenied):
        await f.reader.read(f.base.collector, f.native)


@pytest.mark.parametrize("mode", ["same", "changed", "running"])
async def test_closed_case_service_keeps_exact_native_sources(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    f = await EvaluationCapabilityFixture.create(monkeypatch)
    native = NativeDouble(f.native, mode)
    service = EvaluationCaseCapabilitySourceService(
        cast(EvaluationCaseNativeSourceService, native), f.reader
    )
    if mode == "same":
        result = await service.read_case(f.base.collector, f.native.run_id, 1, f.native.case_id)
        assert result.assessment == "not_scored" and native.reads == 2
    else:
        with pytest.raises(InvalidMutation):
            await service.read_case(f.base.collector, f.native.run_id, 1, f.native.case_id)


async def test_cancellation_and_failure_do_not_return_partial_inventory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationCapabilityFixture.create(monkeypatch)

    async def cancelled(*_: object):  # type: ignore[no-untyped-def]
        raise asyncio.CancelledError

    monkeypatch.setattr(f, "read", cancelled)
    with pytest.raises(asyncio.CancelledError):
        await f.reader.read(f.base.collector, f.native)

    async def timeout(*_: object):  # type: ignore[no-untyped-def]
        raise TimeoutError

    monkeypatch.setattr(f, "read", timeout)
    with pytest.raises(InvalidMutation, match="bound"):
        await f.reader.read(f.base.collector, f.native)


def test_worker_factory_keeps_real_read_adapters_and_no_live_gateway_bindings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gridcrew_persistence.evaluation_capability_sources import SqlEvaluationCapabilitySources
    from gridcrew_persistence.evaluation_decision_sources import SqlEvaluationDecisionSources
    from gridcrew_worker_agent import evaluation_sources
    from sqlalchemy.ext.asyncio import AsyncEngine
    from temporalio.client import Client

    from scripts.generate_openapi import generated_settings

    monkeypatch.setattr(evaluation_sources, "S3ObjectStore", lambda _: object())
    service = evaluation_sources.evaluation_capability_sources(
        generated_settings(), cast(AsyncEngine, None), cast(Client, None)
    )
    assert isinstance(service._capabilities, SqlEvaluationCapabilitySources)
    assert isinstance(service._capabilities._decisions, SqlEvaluationDecisionSources)
    assert service._capabilities._registry is service._capabilities._decisions._checker._registry


async def test_role_revoked_after_final_evidence_io_is_checked_as_one_action_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationCapabilityFixture.create(monkeypatch)

    def revoke(kind: str, number: int) -> None:
        if kind == "evidence" and number == 6:
            f.denied.add("skill:read")

    f.on_read = revoke
    with pytest.raises(AuthorizationDenied):
        await f.reader.read(f.base.collector, f.native)


async def test_orphan_capability_operation_cannot_be_reported_as_zero_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gridcrew_persistence.models import ActivityOperation

    f = await EvaluationCapabilityFixture.create(monkeypatch)
    row = copy(f.rows[ActivityOperation][0])
    row.operation_id = uuid4()
    f.rows[ActivityOperation].append(row)
    with pytest.raises(InvalidMutation, match="orphan"):
        await f.reader.read(f.base.collector, f.native)


async def test_diagnostic_inventory_bound_does_not_silently_truncate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationCapabilityFixture.create(monkeypatch)
    first = f.rows[SkillRun][0]
    for _ in range(64):
        row = copy(first)
        row.id = uuid4()
        f.rows[SkillRun].append(row)
    with pytest.raises(InvalidMutation, match="diagnostic bound"):
        await f.reader.read(f.base.collector, f.native)


@pytest.mark.parametrize("field", ["raw_checksum", "raw_artifact_id", "result_id", "created_by"])
async def test_document_transport_column_and_body_cannot_disagree(
    monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    f = await EvaluationCapabilityFixture.create(monkeypatch, document=True)
    setattr(
        f.rows[DocumentTransportRecord][0], field, "b" * 64 if field == "raw_checksum" else uuid4()
    )
    with pytest.raises(InvalidMutation):
        await f.reader.read(f.base.collector, f.native)


async def test_owner_scoped_reader_uses_actual_task_owner_attributes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gridcrew_application import AuthorizationSnapshot, policy_checksum

    f = await EvaluationCapabilityFixture.create(monkeypatch)
    owner = f.base.task.owner_principal_id
    f.actor = replace(f.actor, principal_id=owner)
    subject = replace(f.base.collector, principal_id=owner)
    original = f.load

    async def owned(**kwargs: object) -> AuthorizationSnapshot:
        snapshot = await original(**kwargs)
        grant = snapshot.grants[0]
        task_actions = ("task:read", "execution:read")
        other = tuple(a for a in grant.actions if a not in task_actions)
        return AuthorizationSnapshot(
            snapshot.context,
            (
                replace(
                    grant,
                    actions=other,
                    checksum=policy_checksum(effect="allow", actions=other, conditions={}),
                ),
                replace(
                    grant,
                    actions=task_actions,
                    conditions={"resource_owner": "actor"},
                    checksum=policy_checksum(
                        effect="allow", actions=task_actions, conditions={"resource_owner": "actor"}
                    ),
                ),
            ),
        )

    monkeypatch.setattr(f, "load", owned)
    result = await f.reader.read(subject, f.native)
    assert result.assessment == "not_scored"


async def test_task_owner_change_after_metadata_io_invalidates_the_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationCapabilityFixture.create(monkeypatch)

    def change(kind: str, number: int) -> None:
        if kind == "evidence" and number == 6:
            f.task = replace(f.task, owner_principal_id=uuid4())

    f.on_read = change
    with pytest.raises(InvalidMutation, match="Task changed"):
        await f.reader.read(f.base.collector, f.native)


async def test_failed_native_step_without_sql_registration_is_retained(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationCapabilityFixture.create(monkeypatch)
    f.rows.clear()
    run, activity = f.native.runs[0], f.native.runs[0].activities[1]
    assert isinstance(activity.fact, NativeStepFact)
    activity = activity.model_copy(
        update={
            "state": "failed",
            "result_checksum": None,
            "failure_code": "native.gridcrewpermissiondenied",
            "fact": activity.fact.model_copy(update={"result": None}),
        }
    )
    f.native = f.native.model_copy(
        update={"runs": (run.model_copy(update={"activities": (run.activities[0], activity)}),)}
    )
    result = await f.reader.read(f.base.collector, f.native)
    assert result.registrations == ()
    assert result.dispatches == ()
    assert len(result.native_activities) == 1
    assert result.native_activities[0].registration_ids == ()
    assert result.native_activities[0].state == "failed"
    assert result.native_activities[0].failure_code == "native.gridcrewpermissiondenied"
