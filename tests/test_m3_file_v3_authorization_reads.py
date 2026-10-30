"""Real file-read producer and historical reader with explicit SQL/blob/IAM test ports."""

import hashlib
from dataclasses import fields
from datetime import timedelta
from typing import cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_application.artifacts import (
    ArtifactObjectStore,
    ArtifactService,
    ArtifactStore,
    EvidenceRecord,
)
from gridcrew_contracts.file_tool_authorizations import FileToolAuthorizationEnvelope
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.historical_file_tool_authorizations import (
    historical_file_tool_authorization,
)

from tests.fixtures.m3_file_v3_authorizations import (
    FileAuthorizationFixture,
    file_authorization_fixture,
)


class EvidencePort:
    def __init__(self, f: FileAuthorizationFixture) -> None:
        self.f = f

    async def get_evidence(self, tenant: UUID, identity: UUID) -> EvidenceRecord | None:
        row = self.f.evidence
        if (tenant, identity) != (row.tenant_id, row.id):
            return None
        return EvidenceRecord(
            **{field.name: getattr(row, field.name) for field in fields(EvidenceRecord)}
        )


async def read(f: FileAuthorizationFixture):  # type: ignore[no-untyped-def]
    base = f.f.f.f
    service = ArtifactService(
        base.authorization,
        cast(ArtifactStore, EvidencePort(f)),
        cast(ArtifactObjectStore, f.files.blobs),
        environment="test",
        max_upload_bytes=1048576,
    )
    return await historical_file_tool_authorization(
        service, base.collector, f.files.blobs, f.request, f.dispatch.document, f.evidence, "test"
    )


@pytest.mark.parametrize("nested", [False, True])
async def test_original_grants_replayed_without_current_execution_permissions(
    monkeypatch: pytest.MonkeyPatch,
    nested: bool,
) -> None:
    f = await file_authorization_fixture(monkeypatch, nested=nested)
    f.f.f.f.original_grants = ()
    before = dict(f.files.blobs.data)
    result = await read(f)
    assert result.verification == "original_checks_replayed" and not result.violations
    assert result.replayed_check_count == len(f.envelope.iam.checks)
    assert result.full_privacy_and_scope == "not_established"
    assert f.files.blobs.data == before
    for private in ("object_key", "credential_ref", "grants", "conditions", "membership_id"):
        assert private not in result.model_dump_json()


@pytest.mark.parametrize("when", ["before", "during"])
async def test_current_reader_revocation_is_enforced_after_private_io(
    monkeypatch: pytest.MonkeyPatch,
    when: str,
) -> None:
    f = await file_authorization_fixture(monkeypatch)
    base = f.f.f.f
    if when == "before":
        base.grants = ()
    else:
        original = f.files.blobs.get_bytes_bounded

        def revoked(key: str, bound: int) -> bytes:
            value = original(key, bound)
            base.grants = ()
            return value

        monkeypatch.setattr(f.files.blobs, "get_bytes_bounded", revoked)
    with pytest.raises(AuthorizationDenied):
        await read(f)


@pytest.mark.parametrize(
    "damage",
    [
        "scope",
        "actor",
        "source",
        "kind",
        "version",
        "time",
        "late",
        "dispatch",
        "checksum",
        "private_hash",
        "private_missing",
        "read_change",
    ],
)
async def test_self_hash_cannot_replace_original_source_or_current_read_binding(
    monkeypatch: pytest.MonkeyPatch,
    damage: str,
) -> None:
    f = await file_authorization_fixture(monkeypatch)
    row, doc = f.evidence, f.document
    if damage == "scope":
        row.workspace_id = uuid4()
    elif damage == "actor":
        row.actor_id = f.dispatch.document.actor_principal_id
    elif damage == "source":
        row.source = "synthetic-other-source"
    elif damage == "kind":
        row.source_kind = "synthetic-other-kind"
        # Property intentionally resolves by source kind; keep a specific SQL source.
        monkeypatch.setattr(FileAuthorizationFixture, "evidence", property(lambda self: row))
    elif damage == "version":
        row.service_or_model_version = "synthetic-other-binding"
    elif damage in {"time", "late", "dispatch", "checksum"}:
        updates: dict[str, object] = (
            {"confirmed_at": f.dispatch.document.dispatched_at - timedelta(seconds=1)}
            if damage == "time"
            else {
                "confirmed_at": (
                    f.request.parent if hasattr(f.request, "parent") else f.request
                ).execution_deadline
            }
            if damage == "late"
            else {"dispatch_id": uuid4()}
            if damage == "dispatch"
            else {"dispatch_checksum": "f" * 64}
        )
        doc = doc.model_copy(update=updates)
        row.verification_details = doc.model_dump(mode="json")
        row.data_time, row.checksum = doc.confirmed_at, payload_checksum(row.verification_details)
    elif damage == "private_hash":
        f.files.blobs.data[doc.object_key] = (b"{}", "application/octet-stream")
    elif damage == "private_missing":
        del f.files.blobs.data[doc.object_key]
    else:
        original = f.files.blobs.get_bytes_bounded

        def changed(key: str, bound: int) -> bytes:
            raw = original(key, bound)
            row.trace_id = "changed-during-source-read"
            return raw

        monkeypatch.setattr(f.files.blobs, "get_bytes_bounded", changed)
    with pytest.raises((InvalidMutation, AuthorizationDenied, KeyError)):
        await read(f)


@pytest.mark.parametrize("denied", [False, True])
async def test_unknown_original_evaluator_preserves_explicit_denial(
    monkeypatch: pytest.MonkeyPatch,
    denied: bool,
) -> None:
    f = await file_authorization_fixture(monkeypatch)
    envelope = f.envelope
    checks = envelope.iam.checks
    if denied:
        checks = (checks[0].model_copy(update={"allowed": False}), *checks[1:])
    iam = envelope.iam.model_copy(update={"evaluator_checksum": "f" * 64, "checks": checks})
    changed = FileToolAuthorizationEnvelope.model_validate(
        envelope.model_copy(update={"iam": iam}).model_dump()
    )
    raw = changed.model_dump_json().encode()
    sha = hashlib.sha256(raw).hexdigest()
    doc = f.document.model_copy(
        update={"evaluator_checksum": "f" * 64, "body_checksum": sha, "body_bytes": len(raw)}
    )
    from gridcrew_contracts.file_tool_authorizations import file_tool_authorization_key

    doc = doc.model_copy(update={"object_key": file_tool_authorization_key("test", doc)})
    f.files.blobs.put_bytes(
        doc.object_key, raw, media_type="application/octet-stream", checksum=sha
    )
    f.evidence.verification_details = doc.model_dump(mode="json")
    f.evidence.checksum = payload_checksum(f.evidence.verification_details)
    result = await read(f)
    assert result.verification == "unavailable_evaluator" and result.replayed_check_count == 0
    assert bool(result.violations) is denied
