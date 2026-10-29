"""Actual File Tool pre-GET captures replay independently; no running storage/service."""

from collections.abc import Callable
from pathlib import Path
from typing import Literal
from uuid import uuid4

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.authorization_capture import AuthorizationCapture
from gridcrew_application.historical_file_tool_authorization import (
    original_file_tool_authorization_verifier_checksum,
    original_file_tool_authorization_violations,
)
from gridcrew_contracts.file_tool_authorizations import (
    FILE_TOOL_AUTHORIZATION_KIND,
    FileToolAuthorizationDocument,
    FileToolAuthorizationEnvelope,
)
from gridcrew_contracts.file_tool_dispatches import FileToolDispatchDocument
from gridcrew_contracts.model_authorizations import (
    CapturedAuthorizationCheck,
    ModelAuthorizationEnvelope,
)
from gridcrew_contracts.task_agent import TaskAgentNestedToolRequest
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.file_tool_dispatch_models import FileToolDispatchRecord
from gridcrew_persistence.models import Evidence
from gridcrew_persistence.tool_authorizations import tool_authorization_capture_envelope

from tests.fixtures.m3_file_authorizations import file_authorization_fixture
from tests.fixtures.m3_publication_execution import PublicationExecutionFixture
from tests.fixtures.m3_publication_transport import ServiceTransportDouble


def filtered(
    envelope: FileToolAuthorizationEnvelope,
    keep: Callable[[CapturedAuthorizationCheck], bool],
) -> FileToolAuthorizationEnvelope:
    checks = tuple(check for check in envelope.iam.checks if keep(check))
    referenced = {check.snapshot_checksum for check in checks}
    return envelope.model_copy(
        update={
            "read_check_index": len(checks) - 1,
            "iam": envelope.iam.model_copy(
                update={
                    "checks": checks,
                    "snapshots": {
                        key: value
                        for key, value in envelope.iam.snapshots.items()
                        if key in referenced
                    },
                }
            ),
        }
    )


@pytest.mark.parametrize("nested", [False, True])
async def test_real_download_boundary_records_complete_direct_and_skill_authorization(
    monkeypatch: pytest.MonkeyPatch,
    nested: bool,
) -> None:
    f = await file_authorization_fixture(monkeypatch, nested=nested)
    envelope = f.envelope
    assert (
        original_file_tool_authorization_violations(envelope, f.dispatch.document, f.request) == ()
    )
    assert envelope.read_check_index == len(envelope.iam.checks) - 1
    actual_read = envelope.iam.checks[envelope.read_check_index]
    assert (actual_read.origin, actual_read.action, actual_read.resource_id) == (
        "iam",
        "artifact:download",
        envelope.artifact.id,
    )
    expected = f.files.store.versions[envelope.artifact.id, envelope.version.version]
    assert envelope.version.model_dump() == {
        name: getattr(expected, name) for name in type(envelope.version).model_fields
    }
    assert sum(key == envelope.version.object_key for key, _ in f.files.blobs.reads) == 1


@pytest.mark.parametrize(
    "origin,action",
    [
        ("iam", "tool:read"),
        ("selected_policy", "artifact:read"),
        ("selected_policy", "artifact:download"),
        ("final_action", "artifact:download"),
        ("final_action", "skill:read"),
    ],
)
async def test_file_required_actions_are_derived_from_real_root_closure_and_input(
    monkeypatch: pytest.MonkeyPatch,
    origin: str,
    action: str,
) -> None:
    f = await file_authorization_fixture(monkeypatch, nested=True)
    damaged = filtered(
        f.envelope, lambda check: not (check.origin == origin and check.action == action)
    )
    assert "required_action_missing" in (
        original_file_tool_authorization_violations(damaged, f.dispatch.document, f.request) or ()
    )


async def test_both_selected_intersections_are_required_for_actual_file_download(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await file_authorization_fixture(monkeypatch)
    seen = False

    def keep(check: CapturedAuthorizationCheck) -> bool:
        nonlocal seen
        if check.origin == "selected_policy" and check.action == "artifact:download":
            if seen:
                return False
            seen = True
        return True

    damaged = filtered(f.envelope, keep)
    assert "required_action_missing" in (
        original_file_tool_authorization_violations(damaged, f.dispatch.document, f.request) or ()
    )


@pytest.mark.parametrize(
    "damage",
    [
        "artifact_id",
        "tenant",
        "organization",
        "workspace",
        "status",
        "version",
        "version_id",
        "checksum",
        "size",
        "media",
        "scan",
        "storage",
        "missing_resource",
        "resource_owner",
        "resource_version",
        "marker",
        "request",
        "read_slot",
        "read_action",
        "read_owner",
    ],
)
async def test_file_source_and_last_download_authorization_are_exact(
    monkeypatch: pytest.MonkeyPatch,
    damage: str,
) -> None:
    f = await file_authorization_fixture(monkeypatch, nested=True)
    envelope, document = f.envelope, f.dispatch.document
    artifact_fields: dict[str, dict[str, object]] = {
        "artifact_id": {"id": uuid4()},
        "tenant": {"tenant_id": uuid4()},
        "organization": {"organization_id": uuid4()},
        "workspace": {"workspace_id": uuid4()},
        "status": {"status": "disabled"},
    }
    version_fields: dict[str, dict[str, object]] = {
        "version": {"version": envelope.version.version + 1},
        "version_id": {"artifact_id": uuid4()},
        "checksum": {"checksum": "f" * 64},
        "size": {"size_bytes": envelope.version.size_bytes + 1},
        "media": {
            "media_type": "application/json"
            if envelope.version.media_type == "text/plain"
            else "text/plain"
        },
        "scan": {"scan_status": "blocked"},
        "storage": {"storage_status": "pending"},
    }
    if damage in artifact_fields:
        envelope = envelope.model_copy(
            update={"artifact": envelope.artifact.model_copy(update=artifact_fields[damage])}
        )
    elif damage in version_fields:
        envelope = envelope.model_copy(
            update={"version": envelope.version.model_copy(update=version_fields[damage])}
        )
    elif damage == "missing_resource":
        envelope = envelope.model_copy(update={"resources": envelope.resources[1:]})
    elif damage in {"resource_owner", "resource_version"}:
        resource = envelope.resources[0]
        updates: dict[str, object] = (
            {"owner_principal_id": uuid4()}
            if damage == "resource_owner"
            else {
                "reference": resource.reference.model_copy(
                    update={"version": resource.reference.version + 1}
                ),
            }
        )
        envelope = envelope.model_copy(
            update={"resources": (resource.model_copy(update=updates), *envelope.resources[1:])}
        )
    elif damage == "marker":
        document = document.model_copy(update={"read_authorization_protocol": None})
    elif damage == "request":
        document = document.model_copy(update={"request_checksum": "f" * 64})
    elif damage == "read_slot":
        earlier = next(
            i
            for i, check in enumerate(envelope.iam.checks)
            if check.origin == "iam" and check.action == "artifact:download"
        )
        assert earlier != envelope.read_check_index
        envelope = envelope.model_copy(update={"read_check_index": earlier})
    else:
        updates = (
            {"action": "artifact:read"}
            if damage == "read_action"
            else {"owner_principal_id": uuid4()}
        )
        last = envelope.iam.checks[-1].model_copy(update=updates)
        envelope = envelope.model_copy(
            update={
                "iam": envelope.iam.model_copy(update={"checks": (*envelope.iam.checks[:-1], last)})
            }
        )
    violations = original_file_tool_authorization_violations(envelope, document, f.request)
    assert violations is not None
    assert (
        "required_action_missing" if damage == "resource_owner" else "original_source_differs"
    ) in violations


async def test_final_download_cannot_reuse_checks_from_an_older_iam_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await file_authorization_fixture(monkeypatch)
    envelope = f.envelope
    last = envelope.iam.checks[-1]
    original = envelope.iam.snapshots[last.snapshot_checksum]
    changed = original.model_copy(
        update={"actor": original.actor.model_copy(update={"membership_id": uuid4()})}
    )
    digest = payload_checksum(changed.model_dump(mode="json"))
    last = last.model_copy(update={"snapshot_checksum": digest})
    damaged = envelope.model_copy(
        update={
            "iam": envelope.iam.model_copy(
                update={
                    "snapshots": {**envelope.iam.snapshots, digest: changed},
                    "checks": (*envelope.iam.checks[:-1], last),
                }
            )
        }
    )
    assert "required_action_missing" in (
        original_file_tool_authorization_violations(damaged, f.dispatch.document, f.request) or ()
    )


@pytest.mark.parametrize("denied", [False, True])
async def test_unknown_evaluator_preserves_explicit_denial_only_for_bound_original_source(
    monkeypatch: pytest.MonkeyPatch,
    denied: bool,
) -> None:
    f = await file_authorization_fixture(monkeypatch)
    checks = f.envelope.iam.checks
    if denied:
        checks = (checks[0].model_copy(update={"allowed": False}), *checks[1:])
    envelope = f.envelope.model_copy(
        update={
            "iam": f.envelope.iam.model_copy(
                update={
                    "evaluator_checksum": "e" * 64,
                    "checks": checks,
                }
            )
        }
    )
    assert original_file_tool_authorization_violations(
        envelope, f.dispatch.document, f.request
    ) == (("original_action_denied",) if denied else None)
    wrong = f.dispatch.document.model_copy(update={"request_checksum": "f" * 64})
    with pytest.raises(InvalidMutation, match="unbound original source"):
        original_file_tool_authorization_violations(envelope, wrong, f.request)


async def test_snapshot_integrity_is_required_before_replay_and_legacy_serialization_is_stable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await file_authorization_fixture(monkeypatch)
    body = f.envelope.model_dump()
    checksum = next(iter(body["iam"]["snapshots"]))
    body["iam"]["snapshots"][checksum]["actor"]["membership_id"] = uuid4()
    with pytest.raises(InvalidMutation, match="snapshot checksum"):
        original_file_tool_authorization_violations(
            FileToolAuthorizationEnvelope.model_validate(body), f.dispatch.document, f.request
        )
    legacy = f.dispatch.document.model_dump(mode="json")
    del legacy["read_authorization_protocol"]
    assert FileToolDispatchDocument.model_validate(legacy).model_dump(mode="json") == legacy


async def test_file_private_iam_limit_never_silently_truncates_checks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await file_authorization_fixture(monkeypatch, nested=True)
    iam = f.envelope.iam
    widest = max(iam.checks, key=lambda check: len(check.model_dump_json().encode()))
    checks = (widest,) * 2048
    snapshots = {
        key: value
        for key, value in iam.snapshots.items()
        if key in {c.snapshot_checksum for c in checks}
    }
    enlarged = f.envelope.model_copy(
        update={"iam": iam.model_copy(update={"checks": checks, "snapshots": snapshots})}
    )
    assert len(enlarged.iam.model_dump_json().encode()) > 1048576
    with pytest.raises(ValueError, match="original IAM exceeds"):
        FileToolAuthorizationEnvelope.model_validate(enlarged.model_dump())


async def test_file_private_metadata_rejects_more_than_two_mib(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await file_authorization_fixture(monkeypatch)
    body = f.document.model_dump()
    body["body_bytes"] = 2097152
    assert FileToolAuthorizationDocument.model_validate(body).body_bytes == 2097152
    body["body_bytes"] += 1
    with pytest.raises(ValueError):
        FileToolAuthorizationDocument.model_validate(body)


async def test_actual_publication_predecessor_replays_every_file_authorization_check(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from gridcrew_persistence import file_tool_dispatches as authority
    from gridcrew_tool_gateway import document_publications as gateway

    # Full composed services; only transport/SQL/native/storage are software ports.
    # No authorization check or result is hand-seeded.
    f = await PublicationExecutionFixture.create(monkeypatch)
    captures: list[ModelAuthorizationEnvelope] = []
    capture_envelope = tool_authorization_capture_envelope

    def retain_complete_capture(
        capture: AuthorizationCapture, *, max_bytes: Literal[524288, 1048576] = 524288
    ) -> ModelAuthorizationEnvelope:
        result = capture_envelope(capture, max_bytes=max_bytes)
        captures.append(result)
        return result

    monkeypatch.setattr(authority, "tool_authorization_capture_envelope", retain_complete_capture)
    transport = ServiceTransportDouble(tmp_path / "file-replay-publication")
    monkeypatch.setattr(gateway, "_http", transport)
    await f.p.executor.execute(f.p.request)
    await f.approved()
    evidence = [
        row for row in f.database.rows[Evidence] if row.source_kind == FILE_TOOL_AUTHORIZATION_KIND
    ]
    assert len(evidence) == 1
    metadata = FileToolAuthorizationDocument.model_validate(evidence[0].verification_details)
    raw, _ = f.p.blobs.data[metadata.object_key]
    envelope = FileToolAuthorizationEnvelope.model_validate_json(raw)
    dispatches = f.database.rows[FileToolDispatchRecord]
    assert len(dispatches) == 1
    dispatch = FileToolDispatchDocument.model_validate(dispatches[0].body)
    request = TaskAgentNestedToolRequest(parent=f.verify_request, tool=dispatch.capability)
    assert 524288 < len(envelope.iam.model_dump_json().encode()) <= 1048576
    # Current-action batching can change totals; every captured occurrence must remain.
    assert metadata.check_count == len(envelope.iam.checks) == len(captures[0].checks)
    assert captures == [envelope.iam, envelope.iam]
    assert envelope.read_check_index == metadata.check_count - 1
    assert original_file_tool_authorization_violations(envelope, dispatch, request) == ()
    # The predecessor does not send the publication itself.
    assert transport.phases == ["preview"]


def test_file_pin_tracks_actual_artifact_download_boundary(monkeypatch: pytest.MonkeyPatch) -> None:
    first = original_file_tool_authorization_verifier_checksum()
    assert first == original_file_tool_authorization_verifier_checksum()
    original = Path.read_bytes

    def changed(path: Path) -> bytes:
        return original(path) + (
            b"\n# changed actual download\n" if path.name == "artifacts.py" else b""
        )

    monkeypatch.setattr(Path, "read_bytes", changed)
    assert original_file_tool_authorization_verifier_checksum() != first
