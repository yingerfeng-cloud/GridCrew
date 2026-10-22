"""Real Gateway/M1 service/result publisher/readback with explicit native/SQL/blob doubles."""

import hashlib
from dataclasses import replace
from datetime import timedelta
from uuid import uuid4, uuid5

import pytest
from gridcrew_application import AuthorizationDenied, IdempotencyConflict, InvalidMutation
from gridcrew_application.artifacts import ArtifactStorageUnavailable
from gridcrew_application.task_file_tools import FileToolDispatchPending, FileToolObservation
from gridcrew_contracts.capability_results import CAPABILITY_RESULT_KIND, CapabilityResultDocument
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.file_tool_authorizations import FILE_TOOL_AUTHORIZATION_KIND
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_contracts.task_agent import TaskAgentNestedToolRequest, TaskAgentReceipt
from gridcrew_persistence.capability_attempt_models import ToolCallAttempt
from gridcrew_persistence.capability_result_models import ToolCallResult
from gridcrew_persistence.file_tool_dispatch_models import FileToolDispatchRecord
from gridcrew_persistence.models import ArtifactEvidenceLink, AuditEvent, Evidence, OutboxEvent

from tests.fixtures.m3_file_results import file_result_fixture


@pytest.mark.parametrize("nested", [False, True])
async def test_actual_file_observation_uploads_and_publishes_reusable_scoped_result(
    monkeypatch: pytest.MonkeyPatch, nested: bool
) -> None:
    f = await file_result_fixture(monkeypatch, nested=nested)
    receipt = await f.gateway.execute_and_publish(f.request, f.publisher)
    rows = f.f.f.rows
    result = rows[ToolCallResult][0]
    doc = CapabilityResultDocument.model_validate(result.body)
    assert result.id == uuid5(doc.attempt_id, "result") == receipt.execution_id
    assert receipt.evidence_id == uuid5(result.id, "evidence")
    assert doc.actor_principal_id != doc.collector_principal_id == f.f.f.f.collector.principal_id
    assert doc.output.artifact_id not in {p.artifact_id for p in f.f.f.f.d.m.references}
    version = f.store.versions[doc.output.artifact_id, doc.output.artifact_version]
    raw = f.blobs.data[version.object_key][0]
    assert hashlib.sha256(raw).hexdigest() == doc.output.checksum
    value = await f.outputs.read_result(f.request, receipt)
    assert raw == assembly_bytes(value.model_dump(mode="json"))
    assert len(rows[ArtifactEvidenceLink]) == len(rows[ToolCallResult]) == 1
    assert len(rows[Evidence]) == 2
    assert {row.source_kind for row in rows[Evidence]} == {
        CAPABILITY_RESULT_KIND,
        FILE_TOOL_AUTHORIZATION_KIND,
    }
    assert rows[ArtifactEvidenceLink][0].status == "active"
    assert rows[AuditEvent][-1].object_id == receipt.evidence_id
    assert rows[OutboxEvent][-1].aggregate_id == receipt.evidence_id
    assert len(rows[ToolCallAttempt]) == len(rows[FileToolDispatchRecord]) == 1
    source_reads = [r for r in f.blobs.reads if r[0].startswith("input/")]
    f.f.f.native_number = 2
    if isinstance(f.request, TaskAgentNestedToolRequest):
        await f.attempts.admit(f.request.parent)
    reused = await f.gateway.execute_and_publish(f.request, f.publisher)
    assert reused == receipt
    assert len(rows[ToolCallAttempt]) == len(rows[FileToolDispatchRecord]) == 1
    assert [r for r in f.blobs.reads if r[0].startswith("input/")] == source_reads
    assert len(rows[ToolCallResult]) == 1


async def test_capture_retry_reuses_exact_m1_upload_and_atomic_facts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await file_result_fixture(monkeypatch)
    observation = await f.gateway.execute(f.request)
    first = await f.publisher.capture(observation)
    before = {model: len(rows) for model, rows in f.f.f.rows.items()}
    again = await f.publisher.capture(observation)
    assert first == again and before == {model: len(rows) for model, rows in f.f.f.rows.items()}
    assert len(f.store.uploads) == 1
    assert all(limit is not None for _, limit in f.blobs.reads)


async def test_late_completed_read_can_be_recorded_but_cannot_be_reused_to_advance_cancelled_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await file_result_fixture(monkeypatch)
    observation = await f.gateway.execute(f.request)
    f.f.f.deny_native = True
    f.f.f.f.original_grants = (f.f.f.f.original_policy,)
    before = f.f.f.f.task.version, f.f.f.f.task.input_digest
    await f.publisher.capture(observation)
    assert len(f.f.f.rows[ToolCallResult]) == 1
    assert (f.f.f.f.task.version, f.f.f.f.task.input_digest) == before
    with pytest.raises((AuthorizationDenied, ModelExecutionProofRejected)):
        await f.publisher.reuse(f.request)


@pytest.mark.parametrize(
    "model", [Evidence, ArtifactEvidenceLink, ToolCallResult, AuditEvent, OutboxEvent]
)
async def test_publication_failure_keeps_only_ordinary_upload_and_rolls_back_result_graph(
    monkeypatch: pytest.MonkeyPatch, model: type[object]
) -> None:
    f = await file_result_fixture(monkeypatch)
    observation = await f.gateway.execute(f.request)
    before_audit, before_outbox = len(f.f.f.rows[AuditEvent]), len(f.f.f.rows[OutboxEvent])
    f.f.f.fail_on = model
    with pytest.raises(RuntimeError, match=r"synthetic\.transaction"):
        await f.publisher.capture(observation)
    assert len(f.store.uploads) == 1
    assert not f.f.f.rows.get(ArtifactEvidenceLink) and not f.f.f.rows.get(ToolCallResult)
    assert [row.source_kind for row in f.f.f.rows[Evidence]] == [FILE_TOOL_AUTHORIZATION_KIND]
    assert (
        len(f.f.f.rows[AuditEvent]) == before_audit
        and len(f.f.f.rows[OutboxEvent]) == before_outbox
    )
    f.f.f.fail_on = None
    with pytest.raises(FileToolDispatchPending):
        await f.gateway.execute_and_publish(f.request, f.publisher)
    # Still-held actual observation can finish publication without a second Tool read.
    await f.publisher.capture(observation)
    assert (
        len(f.store.uploads)
        == len(f.f.f.rows[ToolCallResult])
        == len(f.f.f.rows[ToolCallAttempt])
        == 1
    )


@pytest.mark.parametrize(
    "change", ["owner", "output", "time", "dispatch", "attempt", "collector", "tenant"]
)
async def test_unrelated_observation_or_collector_is_rejected_before_upload(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = await file_result_fixture(monkeypatch)
    observation = await f.gateway.execute(f.request)
    if change == "owner":
        observation = replace(
            observation, dispatch=replace(observation.dispatch, owner_token=uuid4())
        )
    elif change == "output":
        observation = replace(
            observation, output=observation.output.model_copy(update={"size_bytes": 1})
        )
    elif change == "time":
        observation = replace(
            observation,
            observed_at=observation.dispatch.document.dispatched_at - timedelta(seconds=1),
        )
    elif change == "dispatch":
        f.f.f.rows[FileToolDispatchRecord][0].checksum = "f" * 64
    elif change == "attempt":
        f.f.f.rows[ToolCallAttempt][0].task_id = uuid4()
    elif change == "collector":
        f.publisher._collector = observation.dispatch.subject
    else:
        f.publisher._collector = replace(f.publisher._collector, tenant_id=uuid4())
    with pytest.raises((IdempotencyConflict, InvalidMutation, AuthorizationDenied)):
        await f.publisher.capture(observation)
    assert not f.store.uploads and not f.f.f.rows.get(ToolCallResult)


async def test_corrupt_or_unreadable_uploaded_bytes_do_not_create_result_facts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await file_result_fixture(monkeypatch)
    observation = await f.gateway.execute(f.request)
    f.blobs.fail = "read"
    with pytest.raises(ArtifactStorageUnavailable):
        await f.publisher.capture(observation)
    assert f.store.uploads and not f.f.f.rows.get(ToolCallResult)
    assert [row.source_kind for row in f.f.f.rows[Evidence]] == [FILE_TOOL_AUTHORIZATION_KIND]
    f.blobs.fail = None
    await f.publisher.capture(observation)
    assert len(f.store.uploads) == 1


async def test_revoked_collector_during_output_read_cannot_commit_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await file_result_fixture(monkeypatch)
    observation = await f.gateway.execute(f.request)
    original = f.publisher._bytes
    count = 0

    async def revoke(*args: object) -> None:
        nonlocal count
        await original(*args)  # type: ignore[arg-type]
        count += 1
        if count == 2:
            f.f.f.f.grants = ()

    monkeypatch.setattr(f.publisher, "_bytes", revoke)
    with pytest.raises(AuthorizationDenied):
        await f.publisher.capture(observation)
    assert not f.f.f.rows.get(ToolCallResult)
    assert [row.source_kind for row in f.f.f.rows[Evidence]] == [FILE_TOOL_AUTHORIZATION_KIND]


@pytest.mark.parametrize(
    "change", ["evidence", "link", "bytes", "dispatch", "permissions", "wrong_step"]
)
async def test_known_result_requires_current_full_proof_and_does_not_fall_back_to_another_read(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = await file_result_fixture(monkeypatch)
    receipt = await f.gateway.execute_and_publish(f.request, f.publisher)
    reads = [r for r in f.blobs.reads if r[0].startswith("input/")]
    if change == "evidence":
        next(row for row in f.f.f.rows[Evidence] if row.id == receipt.evidence_id).checksum = (
            "f" * 64
        )
    elif change == "link":
        f.f.f.rows[ArtifactEvidenceLink][0].status = "revoked"
    elif change == "bytes":
        version = f.store.versions[receipt.output.artifact_id, receipt.output.artifact_version]
        f.blobs.data[version.object_key] = b"changed", "application/json"
    elif change == "dispatch":
        f.f.f.rows[FileToolDispatchRecord] = []
    elif change == "permissions":
        f.f.f.f.original_grants = (f.f.f.f.original_policy,)
    else:
        with pytest.raises(InvalidMutation, match="exact pending"):
            await f.outputs.read_result(
                f.request, receipt.model_copy(update={"step_key": "unrelated"})
            )
        return
    with pytest.raises((InvalidMutation, AuthorizationDenied, ArtifactStorageUnavailable)):
        await f.gateway.execute_and_publish(f.request, f.publisher)
    assert [r for r in f.blobs.reads if r[0].startswith("input/")] == reads
    assert len(f.f.f.rows[ToolCallAttempt]) == 1
    if change != "dispatch":
        assert len(f.f.f.rows[FileToolDispatchRecord]) == 1


@pytest.mark.parametrize("change", ["permission", "native"])
async def test_initial_publication_still_requires_current_source_before_returning_receipt(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = await file_result_fixture(monkeypatch)
    capture = f.publisher.capture

    async def revoke(observation: FileToolObservation) -> TaskAgentReceipt:
        receipt = await capture(observation)
        if change == "permission":
            f.f.f.f.original_grants = (f.f.f.f.original_policy,)
        else:
            f.f.f.deny_native = True
        return receipt

    monkeypatch.setattr(f.publisher, "capture", revoke)
    with pytest.raises((AuthorizationDenied, ModelExecutionProofRejected)):
        await f.gateway.execute_and_publish(f.request, f.publisher)
    assert len(f.f.f.rows[ToolCallResult]) == len(f.f.f.rows[ToolCallAttempt]) == 1


@pytest.mark.parametrize("change", ["evidence", "link"])
async def test_capture_retry_cannot_repair_changed_evidence_or_revoked_association(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = await file_result_fixture(monkeypatch)
    observation = await f.gateway.execute(f.request)
    await f.publisher.capture(observation)
    if change == "evidence":
        next(
            row for row in f.f.f.rows[Evidence] if row.source_kind == CAPABILITY_RESULT_KIND
        ).verification_status = "unverified"
    else:
        f.f.f.rows[ArtifactEvidenceLink][0].status = "revoked"
    with pytest.raises(IdempotencyConflict, match="Evidence or active"):
        await f.publisher.capture(observation)
    assert len(f.f.f.rows[ToolCallResult]) == len(f.store.uploads) == 1


@pytest.mark.parametrize("denied", ["evidence:create", "artifact_evidence:link"])
async def test_collector_without_publication_rights_cannot_create_output_upload(
    monkeypatch: pytest.MonkeyPatch, denied: str
) -> None:
    f = await file_result_fixture(monkeypatch)
    observation = await f.gateway.execute(f.request)
    grant = f.f.f.f.grants[0]
    from gridcrew_application import policy_checksum

    actions = tuple(a for a in grant.actions if a != denied)
    f.f.f.f.grants = (
        replace(
            grant,
            actions=actions,
            checksum=policy_checksum(effect="allow", actions=actions, conditions={}),
        ),
    )
    with pytest.raises(AuthorizationDenied):
        await f.publisher.capture(observation)
    assert not f.store.uploads and not f.f.f.rows.get(ToolCallResult)
