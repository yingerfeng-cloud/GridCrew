"""Actual File Tool/Artifact/IAM paths with explicit in-memory SQL and byte ports."""

import hashlib
from collections.abc import Callable
from dataclasses import replace
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, IdempotencyConflict, InvalidMutation
from gridcrew_application.artifacts import ArtifactReadCheck, ArtifactStorageUnavailable
from gridcrew_application.historical_file_tool_authorization import (
    original_file_tool_authorization_violations,
)
from gridcrew_application.task_file_tools import FileToolDispatch, FileToolDispatchPending
from gridcrew_contracts.file_tool_authorizations import (
    FILE_TOOL_AUTHORIZATION_KIND,
    FileToolAuthorizationDocument,
    FileToolAuthorizationEnvelope,
)
from gridcrew_persistence.models import AuditEvent, Evidence, OutboxEvent

from tests.fixtures.m3_file_results import FileResultFixture, file_result_fixture


async def read(f: FileResultFixture, dispatch: FileToolDispatch) -> None:
    params = dispatch.document.parameters

    async def authorize(check: ArtifactReadCheck) -> None:
        await f.dispatches.authorize_read(dispatch, check)

    await f.artifacts.download_bounded(
        dispatch.subject,
        params.artifact.artifact_id,
        params.artifact.artifact_version,
        max_bytes=params.expected_size_bytes,
        before_read=authorize,
    )


def evidence(f: FileResultFixture) -> list[Evidence]:
    return [
        row
        for row in f.f.f.rows.get(Evidence, [])
        if row.source_kind == FILE_TOOL_AUTHORIZATION_KIND
    ]


def original_reads(f: FileResultFixture, dispatch: FileToolDispatch) -> list[object]:
    p = dispatch.document.parameters.artifact
    key = f.store.versions[p.artifact_id, p.artifact_version].object_key
    return [r for r in f.blobs.reads if r[0] == key]


@pytest.mark.parametrize("nested", [False, True])
async def test_gateway_records_actual_last_download_authority_before_original_io(
    monkeypatch: pytest.MonkeyPatch,
    nested: bool,
) -> None:
    f = await file_result_fixture(monkeypatch, nested=nested)
    original = f.blobs.get_bytes_bounded
    seen = []

    def checked(key: str, limit: int) -> bytes:
        if "/file-tool-authorizations/" not in key:
            assert len(evidence(f)) == 1
            seen.append(key)
        return original(key, limit)

    monkeypatch.setattr(f.blobs, "get_bytes_bounded", checked)
    observation = await f.gateway.execute(f.request)
    assert len(seen) == 1
    doc = FileToolAuthorizationDocument.model_validate(evidence(f)[0].verification_details)
    envelope = FileToolAuthorizationEnvelope.model_validate_json(f.blobs.data[doc.object_key][0])
    assert envelope.iam.checks[-1].action == "artifact:download"
    assert envelope.iam.checks[-1].origin == "iam"
    assert (
        original_file_tool_authorization_violations(
            envelope, observation.dispatch.document, f.request
        )
        == ()
    )
    with pytest.raises(FileToolDispatchPending):
        await f.gateway.execute(f.request)
    with pytest.raises(IdempotencyConflict):
        await read(f, observation.dispatch)
    assert len(seen) == 1


async def test_file_capture_bound_keeps_every_check_without_relaxing_document_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gridcrew_application.authorization_capture import AuthorizationCapture
    from gridcrew_persistence.tool_authorizations import tool_authorization_capture_envelope

    f = await file_result_fixture(monkeypatch)
    await f.gateway.execute(f.request)
    doc = FileToolAuthorizationDocument.model_validate(evidence(f)[0].verification_details)
    iam = FileToolAuthorizationEnvelope.model_validate_json(f.blobs.data[doc.object_key][0]).iam
    capture = AuthorizationCapture(snapshots=dict(iam.snapshots), checks=list(iam.checks))
    for invalid_limit in cast(tuple[Any, ...], (0, True, 1048576.0, 2097152, 524289)):
        with pytest.raises(InvalidMutation):
            tool_authorization_capture_envelope(capture, max_bytes=invalid_limit)
    while True:
        enlarged = tool_authorization_capture_envelope(capture, max_bytes=1048576)
        if len(enlarged.model_dump_json().encode()) > 524288:
            break
        capture.checks.extend(iam.checks)
    assert enlarged.checks == tuple(capture.checks)
    assert enlarged.snapshots == capture.snapshots
    with pytest.raises(InvalidMutation):
        tool_authorization_capture_envelope(capture)
    capture.checks = [
        iam.checks[index % len(iam.checks)].model_copy(update={"reason_code": "x" * 256})
        for index in range(2048)
    ]
    with pytest.raises(InvalidMutation):
        tool_authorization_capture_envelope(capture, max_bytes=1048576)


@pytest.mark.parametrize("limit", [0, True, 1048576.0, 2097153, 524288])
async def test_private_read_limits_are_explicit_before_storage_io(limit: Any) -> None:
    from gridcrew_persistence.tool_authorizations import read_tool_authorization_bytes

    from tests.fixtures.m3_file_results import MemoryBlobs

    blobs = MemoryBlobs()
    with pytest.raises(InvalidMutation):
        await read_tool_authorization_bytes(blobs, "absent", "0" * 64, 1, max_bytes=limit)
    assert blobs.reads == []


async def test_file_private_bytes_are_bounded_and_document_default_stays_one_megabyte(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gridcrew_persistence.tool_authorizations import read_tool_authorization_bytes

    from tests.fixtures.m3_file_results import MemoryBlobs, Metadata

    blobs, key = MemoryBlobs(), "synthetic-private-envelope"
    raw = b"x" * 1048577
    digest = hashlib.sha256(raw).hexdigest()
    blobs.put_bytes(key, raw, media_type="application/octet-stream", checksum=digest)
    with pytest.raises(InvalidMutation):
        await read_tool_authorization_bytes(blobs, key, digest, len(raw))
    assert blobs.reads == []
    assert (
        await read_tool_authorization_bytes(blobs, key, digest, len(raw), max_bytes=2097152) == raw
    )
    oversized = b"x" * 2097153
    digest = hashlib.sha256(oversized).hexdigest()
    blobs.put_bytes(key, oversized, media_type="application/octet-stream", checksum=digest)
    count = len(blobs.reads)
    with pytest.raises(InvalidMutation):
        await read_tool_authorization_bytes(blobs, key, digest, len(oversized), max_bytes=2097152)
    assert len(blobs.reads) == count
    monkeypatch.setattr(blobs, "head", lambda _: Metadata(1, "application/octet-stream", digest))
    monkeypatch.setattr(blobs, "get_bytes_bounded", lambda *_: oversized)
    with pytest.raises(InvalidMutation):
        await read_tool_authorization_bytes(blobs, key, digest, 1, max_bytes=2097152)


@pytest.mark.parametrize("missing", ["writer", "protocol"])
async def test_unconfigured_and_old_dispatches_cannot_gain_retroactive_read_permission(
    monkeypatch: pytest.MonkeyPatch,
    missing: str,
) -> None:
    f = await file_result_fixture(monkeypatch)
    dispatch = await f.dispatches.claim(f.request)
    if missing == "writer":
        f.dispatches._authorizations = None
    else:
        dispatch = replace(
            dispatch,
            document=dispatch.document.model_copy(update={"read_authorization_protocol": None}),
        )
        assert "read_authorization_protocol" not in dispatch.document.model_dump(mode="json")
    with pytest.raises(InvalidMutation):
        await read(f, dispatch)
    assert not evidence(f) and not original_reads(f, dispatch)


def mutation(f: FileResultFixture, dispatch: FileToolDispatch, change: str) -> Callable[[], None]:
    p = dispatch.document.parameters.artifact

    def apply() -> None:
        if change == "actor":
            f.f.f.f.original_grants = ()
        elif change == "collector":
            f.f.f.f.grants = ()
        elif change == "native":
            f.f.f.native_number = 2
        elif change in {"owner", "requester"}:
            setattr(f.f.f.f.task, f"{change}_principal_id", uuid4())
        elif change == "scope":
            f.store.artifacts[p.artifact_id] = replace(
                f.store.artifacts[p.artifact_id], workspace_id=uuid4()
            )
        elif change == "status":
            f.store.artifacts[p.artifact_id] = replace(
                f.store.artifacts[p.artifact_id], status="archived"
            )
        else:
            fields = cast(
                dict[str, Any],
                {
                    "key": {"object_key": "changed-private-key"},
                    "scan": {"scan_status": "blocked"},
                    "storage": {"storage_status": "pending"},
                    "creator": {"created_by": uuid4()},
                    "checksum": {"checksum": "f" * 64},
                }[change],
            )
            f.store.versions[p.artifact_id, p.artifact_version] = replace(
                f.store.versions[p.artifact_id, p.artifact_version], **fields
            )

    return apply


@pytest.mark.parametrize("stage", ["put", "readback"])
@pytest.mark.parametrize(
    "change",
    [
        "actor",
        "collector",
        "native",
        "owner",
        "requester",
        "scope",
        "status",
        "key",
        "scan",
        "storage",
        "creator",
        "checksum",
    ],
)
async def test_private_witness_io_cannot_extend_permissions_or_rebind_original_source(
    monkeypatch: pytest.MonkeyPatch,
    stage: str,
    change: str,
) -> None:
    from gridcrew_application import ResourceNotFound
    from gridcrew_application.artifacts import ArtifactContentRejected

    f = await file_result_fixture(monkeypatch)
    dispatch = await f.dispatches.claim(f.request)
    alter = mutation(f, dispatch, change)
    original_put, original_read = f.blobs.put_bytes, f.blobs.get_bytes_bounded

    def put(key: str, payload: bytes, *, media_type: str, checksum: str | None = None) -> None:
        original_put(key, payload, media_type=media_type, checksum=checksum)
        if "/file-tool-authorizations/" in key:
            alter()

    def get(key: str, limit: int) -> bytes:
        value = original_read(key, limit)
        if "/file-tool-authorizations/" in key:
            alter()
        return value

    monkeypatch.setattr(
        f.blobs,
        "put_bytes" if stage == "put" else "get_bytes_bounded",
        put if stage == "put" else get,
    )
    with pytest.raises(
        (
            AuthorizationDenied,
            InvalidMutation,
            IdempotencyConflict,
            ArtifactContentRejected,
            ArtifactStorageUnavailable,
            ResourceNotFound,
        )
    ):
        await read(f, dispatch)
    assert not evidence(f) and not original_reads(f, dispatch)


@pytest.mark.parametrize("change", ["actor", "scope", "creator"])
async def test_original_byte_read_still_has_its_post_io_permission_and_source_fence(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    f = await file_result_fixture(monkeypatch)
    dispatch = await f.dispatches.claim(f.request)
    alter = mutation(f, dispatch, change)
    original = f.blobs.get_bytes_bounded

    def get(key: str, limit: int) -> bytes:
        value = original(key, limit)
        if "/file-tool-authorizations/" not in key:
            alter()
        return value

    monkeypatch.setattr(f.blobs, "get_bytes_bounded", get)
    with pytest.raises((AuthorizationDenied, ArtifactStorageUnavailable)):
        await read(f, dispatch)
    # The historical sidecar only records the earlier pre-read admission.
    assert len(evidence(f)) == 1 and len(original_reads(f, dispatch)) == 1


@pytest.mark.parametrize("failed", [Evidence, AuditEvent, OutboxEvent])
async def test_failed_atomic_read_admission_never_reaches_original_bytes(
    monkeypatch: pytest.MonkeyPatch,
    failed: type[object],
) -> None:
    f = await file_result_fixture(monkeypatch)
    dispatch = await f.dispatches.claim(f.request)
    before = {kind: len(rows) for kind, rows in f.f.f.rows.items()}
    f.f.f.fail_on = failed
    with pytest.raises(RuntimeError, match=r"synthetic.transaction.failure"):
        await read(f, dispatch)
    assert {kind: len(rows) for kind, rows in f.f.f.rows.items()} == before
    assert not original_reads(f, dispatch)


@pytest.mark.parametrize("change", ["collector", "owner", "requester"])
async def test_final_collector_and_fresh_task_check_follow_the_last_capture(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    f = await file_result_fixture(monkeypatch)
    dispatch = await f.dispatches.claim(f.request)
    original = f.dispatches._validate_current
    alter = mutation(f, dispatch, change)
    calls = 0

    async def changed(*args: Any) -> None:
        nonlocal calls
        await original(*args)
        calls += 1
        if calls == 2:
            alter()

    monkeypatch.setattr(f.dispatches, "_validate_current", changed)
    with pytest.raises((AuthorizationDenied, InvalidMutation)):
        await read(f, dispatch)
    assert calls == 2 and not evidence(f) and not original_reads(f, dispatch)


@pytest.mark.parametrize("fault", ["put", "read", "corrupt"])
async def test_private_storage_failure_does_not_admit_original_file_read(
    monkeypatch: pytest.MonkeyPatch,
    fault: str,
) -> None:
    f = await file_result_fixture(monkeypatch)
    dispatch = await f.dispatches.claim(f.request)
    if fault == "corrupt":
        original = f.blobs.put_bytes

        def corrupt(key: str, raw: bytes, *, media_type: str, checksum: str | None = None) -> None:
            original(key, raw, media_type=media_type, checksum=checksum)
            f.blobs.data[key] = (raw + b"changed", media_type)

        monkeypatch.setattr(f.blobs, "put_bytes", corrupt)
    else:
        f.blobs.fail = fault
    with pytest.raises((OSError, InvalidMutation)):
        await read(f, dispatch)
    assert not evidence(f) and not original_reads(f, dispatch)
