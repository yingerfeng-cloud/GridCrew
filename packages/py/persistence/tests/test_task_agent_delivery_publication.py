"""Actual source/assembler/M1/publication; SQL, native and blob persistence are explicit doubles."""

import hashlib
from dataclasses import replace
from typing import Any, cast
from uuid import uuid5

import pytest
from gridcrew_application import AuthorizationDenied, IdempotencyConflict, InvalidMutation
from gridcrew_application.artifacts import ArtifactStorageUnavailable
from gridcrew_application.task_delivery import (
    TaskAgentDeliveryAssembler,
    task_delivery_operation_id,
    task_delivery_request_hash,
)
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_contracts.task_delivery import TaskAgentDeliveryDocument, TaskAgentDeliveryEvidence
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.agent_decision_evidence import SqlAgentDecisionEvidence
from gridcrew_persistence.capability_outputs import SqlTaskCapabilityOutputs
from gridcrew_persistence.models import (
    ActivityOperation,
    ArtifactEvidenceLink,
    ArtifactVersion,
    AuditEvent,
    Evidence,
    OutboxEvent,
    TaskDeliverable,
    TaskInputArtifact,
)

from tests.fixtures.m3_task_delivery_publication import publication_fixture


async def test_all_delivery_captures_and_retry_recheck_in_local_caller_transaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    d, publisher = await publication_fixture(monkeypatch)
    shared = publisher._reader, publisher._outputs, publisher._assembler
    store = d.f.f.f
    decisions = store.f.producer
    original_decisions = len(store.f.evidence)
    writer = publisher._authorizations
    assert writer is not None
    original_record = SqlAgentDecisionEvidence._record_in_session
    original_sources = writer.sources
    original_prepare = TaskAgentDeliveryAssembler.prepare
    bound: list[tuple[object, object]] = []
    captures: list[tuple[SqlTaskCapabilityOutputs, bool]] = []
    assembled: list[object] = []

    async def record(reader: SqlAgentDecisionEvidence, session: Any, *args: Any, **kw: Any) -> Any:
        if reader._bound_session is not None:
            assert session is store and reader._read_only
            transaction = session.get_transaction()
            assert transaction is not None and transaction.is_active
            assert cast(object, transaction) is reader._bound_transaction
            bound.append((session, transaction))
        return await original_record(reader, session, *args, **kw)

    async def sources(*args: Any, **kw: Any) -> Any:
        session, _, _, outputs = args
        assert session is store and outputs is not shared[1]
        assert outputs._delivery is not shared[0]
        assert outputs._delivery._decisions._bound_session is session
        captures.append((outputs, bool(store.rows.get(TaskDeliverable))))
        return await original_sources(*args, **kw)

    async def prepare(assembler: TaskAgentDeliveryAssembler, *args: Any, **kw: Any) -> Any:
        if assembler is not shared[2]:
            assembled.append(assembler._outputs)
        return await original_prepare(assembler, *args, **kw)

    monkeypatch.setattr(SqlAgentDecisionEvidence, "_record_in_session", record)
    monkeypatch.setattr(writer, "sources", sources)
    monkeypatch.setattr(TaskAgentDeliveryAssembler, "prepare", prepare)
    first = await publisher.deliver(d.request)
    assert len(captures) == 3 and [written for _, written in captures] == [False, False, True]
    local = captures[0][0]
    assert all(outputs is local for outputs, _ in captures)
    assert assembled and all(outputs is local for outputs in assembled)
    assert bound and len({id(token) for _, token in bound}) == 1
    first_token = bound[0][1]
    bound.clear()
    assembled.clear()
    assert await publisher.deliver(d.request) == first
    assert bound and all(token is not first_token for _, token in bound)
    assert len({id(token) for _, token in bound}) == 1
    assert assembled and all(outputs is not local for outputs in assembled)
    assert len({id(outputs) for outputs in assembled}) == 1 and len(captures) == 3
    assert (publisher._reader, publisher._outputs, publisher._assembler) == shared
    assert shared[1]._delivery is shared[0] and decisions._bound_session is None
    assert not decisions._read_only and len(store.f.evidence) == original_decisions


@pytest.mark.parametrize("multiple", [False, True])
async def test_final_publication_has_real_bytes_and_one_atomic_idempotent_task_fact_graph(
    monkeypatch: pytest.MonkeyPatch, multiple: bool
) -> None:
    d, publisher = await publication_fixture(monkeypatch, multiple=multiple)
    f, rows = d.f, d.f.f.f.rows
    before = f.f.f.f.task.version, f.f.f.f.task.input_digest
    first = await publisher.deliver(d.request)
    c = d.request.decision.inputs.context
    assert first.operation_id == task_delivery_operation_id(c.scope.tenant_id, c.owner_id)
    assert first.evidence_id == uuid5(first.operation_id, "evidence")
    evidence = next(e for e in rows[Evidence] if e.id == first.evidence_id)
    doc = TaskAgentDeliveryEvidence.model_validate(evidence.verification_details)
    version = f.store.versions[first.output_artifact_id, first.output_artifact_version]
    raw = f.blobs.data[version.object_key][0]
    manifest = TaskAgentDeliveryDocument.model_validate_json(raw, strict=True)
    assert manifest.request_checksum == doc.request_checksum
    assert manifest.plan == d.request.plan and len(manifest.results) == (2 if multiple else 1)
    assert hashlib.sha256(raw).hexdigest() == doc.output.checksum == first.output_checksum
    assert first.source_checksum == doc.source.checksum and first.byte_count == doc.source_bytes
    assert doc.output_bytes == len(raw) and doc.actor_principal_id != doc.collector_principal_id
    assert evidence.checksum == payload_checksum(doc.model_dump(mode="json"))
    operation = next(o for o in rows[ActivityOperation] if o.operation_id == first.operation_id)
    assert (operation.state, operation.operation_type, operation.external_receipt) == (
        "applied",
        "agent_delivery",
        first.model_dump(mode="json"),
    )
    assert operation.result_digest == payload_checksum(first.model_dump(mode="json"))
    assert rows[TaskDeliverable][0].relation_type == "agent_result"
    assert rows[AuditEvent][-1].action == "task:agent_delivery_recorded"
    assert rows[OutboxEvent][-1].event_type == "gridcrew.task.agent_delivery_recorded.v1"
    assert before == (f.f.f.f.task.version, f.f.f.f.task.input_digest)
    counts = {m: len(rs) for m, rs in rows.items()}
    uploads = len(f.store.uploads)
    assert await publisher.deliver(d.request) == first
    assert {m: len(rs) for m, rs in rows.items()} == counts
    assert len(f.store.uploads) == uploads


@pytest.mark.parametrize(
    "model",
    [ActivityOperation, Evidence, ArtifactEvidenceLink, TaskDeliverable, AuditEvent, OutboxEvent],
)
async def test_atomic_failure_keeps_only_ordinary_upload_and_retry_finishes_once(
    monkeypatch: pytest.MonkeyPatch, model: type[object]
) -> None:
    d, publisher = await publication_fixture(monkeypatch)
    f = d.f
    before = {m: len(rs) for m, rs in f.f.f.rows.items()}
    uploads = len(f.store.uploads)
    f.f.f.fail_on = model
    with pytest.raises(RuntimeError, match=r"synthetic\.transaction"):
        await publisher.deliver(d.request)
    assert {m: len(rs) for m, rs in f.f.f.rows.items()} == before
    assert len(f.store.uploads) == uploads + 1
    f.f.f.fail_on = None
    result = await publisher.deliver(d.request)
    assert len(f.store.uploads) == uploads + 1
    assert len(f.f.f.rows[TaskDeliverable]) == 1
    assert sum(o.operation_id == result.operation_id for o in f.f.f.rows[ActivityOperation]) == 1


@pytest.mark.parametrize(
    "change", ["fence", "receipt", "digest", "evidence", "link", "deliverable", "output", "orphan"]
)
async def test_retry_cannot_repair_missing_revoked_or_changed_publication_facts(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    d, publisher = await publication_fixture(monkeypatch)
    f, rows = d.f, d.f.f.f.rows
    result = await publisher.deliver(d.request)
    operation = next(o for o in rows[ActivityOperation] if o.operation_id == result.operation_id)
    evidence = next(e for e in rows[Evidence] if e.id == result.evidence_id)
    if change == "fence":
        operation.state = "compensated"
    elif change == "receipt":
        operation.external_receipt = {**operation.external_receipt, "output_checksum": "0" * 64}
    elif change == "digest":
        operation.result_digest = "0" * 64
    elif change == "evidence":
        evidence.verification_details = {
            **evidence.verification_details,
            "request_checksum": "0" * 64,
        }
    elif change == "link":
        next(
            r for r in rows[ArtifactEvidenceLink] if r.evidence_id == result.evidence_id
        ).status = "revoked"
    elif change == "deliverable":
        rows[TaskDeliverable] = []
    elif change == "orphan":
        rows[ActivityOperation] = [o for o in rows[ActivityOperation] if o is not operation]
    else:
        v = f.store.versions[result.output_artifact_id, result.output_artifact_version]
        f.blobs.data[v.object_key] = b"{}", "application/json"
    counts, uploads = {m: len(rs) for m, rs in rows.items()}, len(f.store.uploads)
    with pytest.raises((IdempotencyConflict, InvalidMutation, ArtifactStorageUnavailable)):
        await publisher.deliver(d.request)
    assert {m: len(rs) for m, rs in f.f.f.rows.items()} == counts
    assert len(f.store.uploads) == uploads


@pytest.mark.parametrize("change", ["missing", "checksum", "unavailable"])
async def test_final_receipt_uses_actual_primary_input_not_arbitrary_model_input_reference(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    d, publisher = await publication_fixture(monkeypatch)
    f, rows = d.f, d.f.f.f.rows
    if change == "missing":
        rows[TaskInputArtifact] = []
    elif change == "checksum":
        rows[ArtifactVersion][0].checksum = "0" * 64
    else:
        rows[ArtifactVersion][0].storage_status = "lost"
    uploads = len(f.store.uploads)
    with pytest.raises(InvalidMutation):
        await publisher.deliver(d.request)
    assert len(f.store.uploads) == uploads and not rows.get(TaskDeliverable)


@pytest.mark.parametrize("change", ["native", "permission", "source_link"])
async def test_upload_cannot_leave_delivery_source_permission_or_proof_stale(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    d, publisher = await publication_fixture(monkeypatch)
    f = d.f
    read = publisher._bytes

    async def change_after_upload(*args: object) -> None:
        await read(*args)  # type: ignore[arg-type]
        if change == "native":
            d.native.denied = True
        elif change == "permission":
            f.f.f.f.original_grants = (f.f.f.f.original_policy,)
        else:
            f.f.f.rows[ArtifactEvidenceLink][0].status = "revoked"

    monkeypatch.setattr(publisher, "_bytes", change_after_upload)
    uploads = len(f.store.uploads)
    with pytest.raises((InvalidMutation, ModelExecutionProofRejected, AuthorizationDenied)):
        await publisher.deliver(d.request)
    assert len(f.store.uploads) == uploads + 1 and not f.f.f.rows.get(TaskDeliverable)


async def test_final_collector_snapshot_is_checked_after_whole_source_revalidation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    d, publisher = await publication_fixture(monkeypatch)
    prepare = TaskAgentDeliveryAssembler.prepare
    calls = 0

    async def revoke(*args: object) -> object:
        nonlocal calls
        result = await prepare(*args)  # type: ignore[arg-type]
        calls += 1
        if calls == 2:
            d.f.f.f.f.grants = ()
        return result

    monkeypatch.setattr(TaskAgentDeliveryAssembler, "prepare", revoke)
    with pytest.raises(AuthorizationDenied):
        await publisher.deliver(d.request)
    assert not d.f.f.f.rows.get(TaskDeliverable)


async def test_compensation_fence_arriving_during_upload_cannot_be_overwritten(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    d, publisher = await publication_fixture(monkeypatch)
    f = d.f
    upload = f.artifacts.upload_version
    c = d.request.decision.inputs.context
    identity = task_delivery_operation_id(c.scope.tenant_id, c.owner_id)

    async def fence(*args: object, **kwargs: object) -> object:
        result = await upload(*args, **kwargs)  # type: ignore[arg-type]
        f.f.f.rows.setdefault(ActivityOperation, []).extend(
            [
                ActivityOperation(
                    tenant_id=c.scope.tenant_id,
                    operation_id=identity,
                    task_id=c.owner_id,
                    operation_type="agent_delivery",
                    target_type="task",
                    target_id=c.owner_id,
                    request_hash=task_delivery_request_hash(
                        c.scope.tenant_id, c.owner_id, "software"
                    ),
                    state="compensated",
                    first_run_id="software",
                    attempt_count=0,
                )
            ]
        )
        return result

    monkeypatch.setattr(f.artifacts, "upload_version", fence)
    with pytest.raises(IdempotencyConflict, match="fenced"):
        await publisher.deliver(d.request)
    assert (
        next(o for o in f.f.f.rows[ActivityOperation] if o.operation_id == identity).state
        == "compensated"
    )
    assert not f.f.f.rows.get(TaskDeliverable)


async def test_uncommitted_upload_response_cannot_publish_task_facts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    d, publisher = await publication_fixture(monkeypatch)
    upload = d.f.artifacts.upload_version

    async def changed(*args: object, **kwargs: object) -> object:
        result = await upload(*args, **kwargs)  # type: ignore[arg-type]
        return replace(result, state="staged")

    monkeypatch.setattr(d.f.artifacts, "upload_version", changed)
    with pytest.raises(InvalidMutation, match="committed"):
        await publisher.deliver(d.request)
    assert not d.f.f.f.rows.get(TaskDeliverable)


async def test_primary_must_be_original_goal_even_when_another_input_is_authorized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    d, publisher = await publication_fixture(monkeypatch)
    f, rows = d.f, d.f.f.f.rows
    other = d.request.decision.inputs.input_references[1]
    version = f.store.versions[other.artifact_id, other.artifact_version]
    primary = rows[TaskInputArtifact][0]
    primary.artifact_id, primary.artifact_version = other.artifact_id, other.artifact_version
    rows[ArtifactVersion].append(
        ArtifactVersion(
            tenant_id=primary.tenant_id,
            artifact_id=other.artifact_id,
            version=other.artifact_version,
            checksum=version.checksum,
            size_bytes=version.size_bytes,
            media_type=version.media_type,
            storage_status=version.storage_status,
            scan_status=version.scan_status,
        )
    )
    uploads = len(f.store.uploads)
    with pytest.raises(InvalidMutation, match="original cognition"):
        await publisher.deliver(d.request)
    assert len(f.store.uploads) == uploads and not rows.get(TaskDeliverable)
