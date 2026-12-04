"""Actual publication producer/reader over explicit SQL, IAM, blob and HTTP ports.

These checks use synthetic sources and do not contact any original service.
"""

import hashlib
from dataclasses import fields, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import (
    AuthorizationDenied,
    AuthorizationRequest,
    InvalidMutation,
    ResourceAttributes,
    ResourceNotFound,
    ResourceScope,
)
from gridcrew_application.artifacts import (
    ArtifactObjectStore,
    ArtifactService,
    ArtifactStore,
    EvidenceRecord,
    StoredObjectMetadata,
)
from gridcrew_contracts.publication_authorizations import (
    HistoricalPublicationAuthorization,
    PublicationAuthorizationEnvelope,
    PublicationAuthorizationPhase,
    publication_authorization_key,
)
from gridcrew_contracts.task_publication_previews import TaskPublicationPreviewRequest
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.historical_publication_authorizations import (
    historical_publication_authorization,
)
from gridcrew_persistence.models import Evidence
from gridcrew_persistence.selected_permissions import require_current_actions

from tests.fixtures.m3_publication_authorizations import publication_authorization_fixture


class EvidencePort:
    def __init__(self, row: Evidence, *, changed_header: bool = False) -> None:
        self.row, self.changed_header = row, changed_header

    async def get_evidence(self, tenant: UUID, identity: UUID) -> EvidenceRecord | None:
        row = self.row
        if (tenant, identity) != (row.tenant_id, row.id):
            return None
        record = EvidenceRecord(
            **{field.name: getattr(row, field.name) for field in fields(EvidenceRecord)}
        )
        return (
            replace(record, trace_id="synthetic-other-read-header")
            if self.changed_header
            else record
        )


async def read(
    f: Any, *, row: Evidence | None = None, changed_header: bool = False
) -> HistoricalPublicationAuthorization:
    original = row if row is not None else f.evidence
    p = f.f.p
    service = ArtifactService(
        p.authorization,
        cast(ArtifactStore, EvidencePort(original, changed_header=changed_header)),
        cast(ArtifactObjectStore, p.blobs),
        environment="test",
        max_upload_bytes=1048576,
    )
    task = f.f.base.task
    task_source = (
        task.id,
        task.tenant_id,
        task.organization_id,
        task.workspace_id,
        task.owner_principal_id,
        task.employee_release_id,
    )

    async def require_current_sources() -> None:
        current = f.f.base.task
        if (
            current.id,
            current.tenant_id,
            current.organization_id,
            current.workspace_id,
            current.owner_principal_id,
            current.employee_release_id,
        ) != task_source:
            raise InvalidMutation("Synthetic current Task changed during historical reads")
        scope = ResourceScope(current.tenant_id, current.organization_id, current.workspace_id)
        # This software Task has no execution projection, matching the existing
        # EvaluationPublicationFixture's explicit pending source representation.
        attributes = ResourceAttributes(current.owner_principal_id, "pending")
        targets = [
            (AuthorizationRequest("task:read", "task", current.id, scope), attributes),
            (
                AuthorizationRequest("execution:read", "workflow_execution", current.id, scope),
                attributes,
            ),
        ]
        if not isinstance(f.request, TaskPublicationPreviewRequest):
            approval = f.request.approval
            assert approval is not None
            targets.append(
                (
                    AuthorizationRequest("approval:read", "approval", approval.approval_id, scope),
                    attributes,
                )
            )
        await require_current_actions(p.authorization, f.f.base.collector, tuple(targets))

    return await historical_publication_authorization(
        service,
        f.f.base.collector,
        p.blobs,
        f.request,
        f.dispatch,
        original,
        "test",
        intent=f.intent,
        write_checksum=f.write_checksum,
        require_current_sources=require_current_sources,
    )


@pytest.mark.parametrize("phase", ["preview", "lookup", "write"])
async def test_original_publication_permissions_replay_independently_of_current_executor(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, phase: PublicationAuthorizationPhase
) -> None:
    f = await publication_authorization_fixture(monkeypatch, tmp_path, phase=phase)
    f.f.p.iam.identities_denied.add(f.document.actor_principal_id)
    original = dict(f.f.p.blobs.data)
    result = await read(f)
    assert result.verification == "original_checks_replayed"
    assert not result.violations
    assert result.replayed_check_count == len(f.envelope.iam.checks)
    assert result.full_privacy_and_scope == "not_established"
    assert f.f.p.blobs.data == original
    for private in (
        "object_key",
        "credential_ref",
        "approval_document",
        "grants",
        "conditions",
        "membership_id",
    ):
        assert private not in result.model_dump_json()


@pytest.mark.parametrize("phase", ["preview", "lookup", "write"])
@pytest.mark.parametrize("when", ["before", "during"])
async def test_publication_authorization_source_requires_current_reader_before_and_after_io(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    phase: PublicationAuthorizationPhase,
    when: str,
) -> None:
    f = await publication_authorization_fixture(monkeypatch, tmp_path, phase=phase)
    p, reader = f.f.p, f.f.base.collector.principal_id
    calls = 0
    original = p.blobs.get_bytes_bounded

    def bounded_read(key: str, bound: int) -> bytes:
        nonlocal calls
        calls += 1
        result = original(key, bound)
        if when == "during":
            p.iam.identities_denied.add(reader)
        return result

    monkeypatch.setattr(p.blobs, "get_bytes_bounded", bounded_read)
    if when == "before":
        p.iam.identities_denied.add(reader)
    with pytest.raises(AuthorizationDenied):
        await read(f)
    assert calls == (0 if when == "before" else 1)


@pytest.mark.parametrize("phase", ["preview", "lookup", "write"])
async def test_sql_inventory_and_protected_evidence_must_match_before_blob_io(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, phase: PublicationAuthorizationPhase
) -> None:
    f = await publication_authorization_fixture(monkeypatch, tmp_path, phase=phase)
    calls = 0
    original = f.f.p.blobs.get_bytes_bounded

    def bounded_read(key: str, bound: int) -> bytes:
        nonlocal calls
        calls += 1
        return original(key, bound)

    monkeypatch.setattr(f.f.p.blobs, "get_bytes_bounded", bounded_read)
    with pytest.raises(InvalidMutation):
        await read(f, changed_header=True)
    assert calls == 0


@pytest.mark.parametrize("phase", ["preview", "lookup", "write"])
@pytest.mark.parametrize(
    "damage",
    [
        "scope",
        "actor",
        "source",
        "kind",
        "binding",
        "early",
        "future",
        "dispatch",
        "dispatch_checksum",
        "native_checksum",
        "intent_checksum",
        "physical_phase",
        "authority_phase",
        "request_checksum",
        "private_hash",
        "private_missing",
        "read_change",
    ],
)
async def test_publication_self_checksum_cannot_replace_original_dispatch_or_source(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    phase: PublicationAuthorizationPhase,
    damage: str,
) -> None:
    f = await publication_authorization_fixture(monkeypatch, tmp_path, phase=phase)
    row, document = f.evidence, f.document
    if damage == "scope":
        row.workspace_id = uuid4()
    elif damage == "actor":
        row.actor_id = document.actor_principal_id
    elif damage == "source":
        row.source = "synthetic-other-source"
    elif damage == "kind":
        row.source_kind = "synthetic-other-kind"
    elif damage == "binding":
        row.service_or_model_version = "synthetic-other-binding"
    elif damage in {
        "early",
        "future",
        "dispatch",
        "dispatch_checksum",
        "native_checksum",
        "intent_checksum",
        "physical_phase",
        "authority_phase",
        "request_checksum",
    }:
        updates: dict[str, object]
        if damage == "early":
            updates = {"confirmed_at": document.confirmed_at - timedelta(days=2)}
        elif damage == "future":
            updates = {"confirmed_at": datetime.now(UTC) + timedelta(days=2)}
        elif damage == "dispatch":
            updates = {"dispatch_id": uuid4()}
        elif damage in {"physical_phase", "authority_phase"}:
            original_phase = getattr(document, damage)
            updates = {damage: "write" if original_phase != "write" else "preview"}
        else:
            updates = {damage: "f" * 64}
        document = document.model_copy(update=updates)
        row.verification_details = document.model_dump(mode="json")
        row.data_time = document.confirmed_at
        row.checksum = payload_checksum(row.verification_details)
    elif damage == "private_hash":
        f.f.p.blobs.data[document.object_key] = (b"{}", "application/octet-stream")
    elif damage == "private_missing":
        del f.f.p.blobs.data[document.object_key]
    else:
        original = f.f.p.blobs.get_bytes_bounded

        def changed(key: str, bound: int) -> bytes:
            body = original(key, bound)
            row.trace_id = "synthetic-changed-during-read"
            return body

        monkeypatch.setattr(f.f.p.blobs, "get_bytes_bounded", changed)
    with pytest.raises(
        (InvalidMutation, AuthorizationDenied, ResourceNotFound, ValueError, KeyError)
    ):
        await read(f, row=row)


@pytest.mark.parametrize("phase", ["preview", "lookup", "write"])
@pytest.mark.parametrize("denied", [False, True])
async def test_unknown_publication_evaluator_retains_known_original_denial_without_pass(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    phase: PublicationAuthorizationPhase,
    denied: bool,
) -> None:
    f = await publication_authorization_fixture(monkeypatch, tmp_path, phase=phase)
    row, envelope = f.evidence, f.envelope
    checks = envelope.iam.checks
    if denied:
        checks = (checks[0].model_copy(update={"allowed": False}), *checks[1:])
    iam = envelope.iam.model_copy(update={"evaluator_checksum": "f" * 64, "checks": checks})
    changed = PublicationAuthorizationEnvelope.model_validate(
        envelope.model_copy(update={"iam": iam}).model_dump()
    )
    raw = changed.model_dump_json().encode()
    checksum = hashlib.sha256(raw).hexdigest()
    document = f.document.model_copy(
        update={"evaluator_checksum": "f" * 64, "body_checksum": checksum, "body_bytes": len(raw)}
    )
    document = document.model_copy(
        update={"object_key": publication_authorization_key("test", document)}
    )
    f.f.p.blobs.put_bytes(
        document.object_key, raw, media_type="application/octet-stream", checksum=checksum
    )
    row.verification_details = document.model_dump(mode="json")
    row.checksum = payload_checksum(row.verification_details)
    result = await read(f, row=row)
    assert result.verification == "unavailable_evaluator" and result.replayed_check_count == 0
    assert bool(result.violations) is denied
    assert result.full_privacy_and_scope == "not_established"


@pytest.mark.parametrize("phase", ["lookup", "write"])
@pytest.mark.parametrize("when", ["before", "during"])
async def test_current_approval_permission_is_required_independently_of_evidence_read(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    phase: PublicationAuthorizationPhase,
    when: str,
) -> None:
    f = await publication_authorization_fixture(monkeypatch, tmp_path, phase=phase)
    p, calls = f.f.p, 0
    original = p.blobs.get_bytes_bounded

    def changed(key: str, bound: int) -> bytes:
        nonlocal calls
        calls += 1
        value = original(key, bound)
        p.iam.denied.add("approval:read")
        return value

    monkeypatch.setattr(p.blobs, "get_bytes_bounded", changed)
    if when == "before":
        p.iam.denied.add("approval:read")
    with pytest.raises(AuthorizationDenied):
        await read(f)
    assert calls == (0 if when == "before" else 1)
    assert "evidence:read" not in p.iam.denied


@pytest.mark.parametrize("phase", ["preview", "lookup", "write"])
async def test_current_task_scope_change_during_private_reads_is_not_a_historical_pass(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, phase: PublicationAuthorizationPhase
) -> None:
    f = await publication_authorization_fixture(monkeypatch, tmp_path, phase=phase)
    original = f.f.p.blobs.get_bytes_bounded

    def changed(key: str, bound: int) -> bytes:
        value = original(key, bound)
        f.f.base.task.workspace_id = uuid4()
        return value

    monkeypatch.setattr(f.f.p.blobs, "get_bytes_bounded", changed)
    with pytest.raises(InvalidMutation):
        await read(f)


@pytest.mark.parametrize(
    ("phase", "change"),
    [
        ("preview", "evidence:read"),
        ("lookup", "evidence:read"),
        ("write", "evidence:read"),
        ("lookup", "approval:read"),
        ("write", "approval:read"),
        ("preview", "header"),
        ("lookup", "header"),
        ("write", "header"),
    ],
)
async def test_metadata_head_is_not_a_transferable_private_get_permission(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    phase: PublicationAuthorizationPhase,
    change: str,
) -> None:
    f = await publication_authorization_fixture(monkeypatch, tmp_path, phase=phase)
    row, p = f.evidence, f.f.p
    original_head, original_get = p.blobs.head, p.blobs.get_bytes_bounded
    gets = 0

    def changed_head(key: str) -> StoredObjectMetadata:
        metadata = original_head(key)
        if change == "header":
            row.trace_id = "synthetic-header-changed-after-head"
        else:
            p.iam.denied.add(change)
        return cast(StoredObjectMetadata, metadata)

    def counted_get(key: str, bound: int) -> bytes:
        nonlocal gets
        gets += 1
        return original_get(key, bound)

    monkeypatch.setattr(p.blobs, "head", changed_head)
    monkeypatch.setattr(p.blobs, "get_bytes_bounded", counted_get)
    with pytest.raises(InvalidMutation if change == "header" else AuthorizationDenied):
        await read(f, row=row)
    assert gets == 0
