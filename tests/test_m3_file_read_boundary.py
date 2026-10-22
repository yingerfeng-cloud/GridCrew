"""Actual Artifact/IAM logic at File Tool's private archival boundary.

Mutable persistence, IAM lookup and bounded blob ports are software fixtures;
no database, private service, model or infrastructure is contacted.
"""

import asyncio
from uuid import UUID

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation, ResourceNotFound
from gridcrew_application.artifacts import (
    ArtifactContentRejected,
    ArtifactReadCheck,
    ArtifactReadSource,
    ArtifactRecord,
    ArtifactStorageUnavailable,
    ArtifactTooLarge,
)
from gridcrew_application.authorization_capture import capture_authorizations

from tests.fixtures.artifact_download_race import REJECTED_CHANGES, DownloadRace


def _error(change: str) -> type[Exception]:
    if change in {"revoked", "membership_removed", "artifact_disabled"}:
        return AuthorizationDenied
    if change in {"artifact_missing", "version_missing", "storage_unavailable"}:
        return ResourceNotFound
    if change in {"scan_blocked", "scan_failed"}:
        return ArtifactContentRejected
    return ArtifactStorageUnavailable


@pytest.mark.parametrize("change", REJECTED_CHANGES)
@pytest.mark.parametrize("initial_check", [False, True])
async def test_boundary_rechecks_current_source_and_rights_before_any_get(
    change: str, initial_check: bool
) -> None:
    f = DownloadRace()
    f.release.set()

    async def boundary(check: ArtifactReadCheck) -> None:
        if initial_check:
            source = await check()
            assert source.artifact == f.artifact and source.version == f.version
        # Represents a change while the producer writes/reads its private
        # authorization bytes. Neither an old check nor an old scope is a grant.
        f.change(change)
        await check()

    with pytest.raises(_error(change)) as rejected:
        await f.service.download_bounded(
            f.subject, f.identity, 1, max_bytes=len(f.payload), before_read=boundary
        )
    assert not f.reads
    assert f.payload.decode() not in str(rejected.value)
    assert "private-original-object" not in str(rejected.value)
    if change in {"revoked", "membership_removed", "artifact_disabled"}:
        assert f.denials


@pytest.mark.parametrize("scan_status", ["clean", "not_scanned"])
@pytest.mark.parametrize("change", ["unchanged", "ordinary_update", "scan_improved"])
async def test_each_successful_callback_reads_and_authorizes_current_metadata(
    scan_status: str, change: str
) -> None:
    f = DownloadRace(scan_status=scan_status)
    f.release.set()
    observed: list[ArtifactReadSource] = []

    async def boundary(check: ArtifactReadCheck) -> None:
        assert not f.reads
        with capture_authorizations() as first:
            observed.append(await check())
        f.change(change)
        with capture_authorizations() as second:
            observed.append(await check())
        for capture in (first, second):
            assert len(capture.checks) == 1
            assert capture.checks[0].action == "artifact:download"
            assert capture.checks[0].allowed is True
        assert not f.reads

    downloaded = await f.service.download_bounded(
        f.subject, f.identity, 1, max_bytes=len(f.payload), before_read=boundary
    )
    assert downloaded.content == f.payload
    assert downloaded.filename == f"artifact-{f.identity}-v1.txt"
    assert observed[-1].artifact == f.artifact and observed[-1].version == f.version
    assert f.reads == [("test/private-original-object", len(f.payload))]
    if change == "ordinary_update":
        assert observed[0].artifact.title != observed[-1].artifact.title
    if scan_status == "not_scanned" and change == "scan_improved":
        assert observed[0].version.scan_status == "not_scanned"
        assert observed[-1].version.scan_status == "clean"


async def test_actual_get_waits_for_archival_boundary_to_finish() -> None:
    f = DownloadRace()
    f.release.set()
    archive_started, archive_complete = asyncio.Event(), asyncio.Event()

    async def boundary(check: ArtifactReadCheck) -> None:
        await check()
        archive_started.set()
        await archive_complete.wait()
        await check()

    pending = asyncio.create_task(
        f.service.download_bounded(
            f.subject, f.identity, 1, max_bytes=len(f.payload), before_read=boundary
        )
    )
    try:
        await asyncio.wait_for(archive_started.wait(), 3)
        assert not f.reads and not pending.done()
        f.enabled = False
    finally:
        archive_complete.set()
    with pytest.raises(AuthorizationDenied):
        await asyncio.wait_for(pending, 3)
    assert not f.reads


async def test_boundary_must_call_actual_check_not_supply_a_source() -> None:
    f = DownloadRace()
    f.release.set()

    async def boundary(check: ArtifactReadCheck) -> None:
        # Returning normally does not assert that the source was checked.
        assert callable(check)

    with pytest.raises(InvalidMutation):
        await f.service.download_bounded(
            f.subject, f.identity, 1, max_bytes=len(f.payload), before_read=boundary
        )
    assert not f.reads


@pytest.mark.parametrize("initial_check", [False, True])
@pytest.mark.parametrize("failure_type", [RuntimeError, asyncio.CancelledError])
async def test_archival_callback_failure_prevents_get(
    initial_check: bool, failure_type: type[BaseException]
) -> None:
    f = DownloadRace()
    f.release.set()

    async def boundary(check: ArtifactReadCheck) -> None:
        if initial_check:
            await check()
        raise failure_type("synthetic archival failure")

    with pytest.raises(failure_type, match="synthetic archival failure"):
        await f.service.download_bounded(
            f.subject, f.identity, 1, max_bytes=len(f.payload), before_read=boundary
        )
    assert not f.reads


@pytest.mark.parametrize("restore", [False, True])
async def test_swallowed_failed_recheck_cannot_reuse_an_earlier_success(restore: bool) -> None:
    f = DownloadRace()
    f.release.set()

    async def boundary(check: ArtifactReadCheck) -> None:
        await check()
        f.enabled = False
        with pytest.raises(AuthorizationDenied):
            await check()
        if restore:
            f.enabled = True
            with pytest.raises(InvalidMutation):
                await check()

    with pytest.raises(InvalidMutation):
        await f.service.download_bounded(
            f.subject, f.identity, 1, max_bytes=len(f.payload), before_read=boundary
        )
    assert not f.reads and f.denials


@pytest.mark.parametrize("callback_fails", [False, True])
async def test_retained_check_cannot_be_reused_after_boundary_closes(callback_fails: bool) -> None:
    f = DownloadRace()
    f.release.set()
    retained: list[ArtifactReadCheck] = []

    async def boundary(check: ArtifactReadCheck) -> None:
        retained.append(check)
        await check()
        if callback_fails:
            raise RuntimeError("synthetic archival failure")

    operation = f.service.download_bounded(
        f.subject, f.identity, 1, max_bytes=len(f.payload), before_read=boundary
    )
    if callback_fails:
        with pytest.raises(RuntimeError):
            await operation
    else:
        assert (await operation).content == f.payload
    with capture_authorizations() as capture:
        with pytest.raises(InvalidMutation):
            await retained[0]()
    assert not capture.checks
    assert len(f.reads) == (0 if callback_fails else 1)


@pytest.mark.parametrize("change", ["revoked", "workspace", "version_key", "scan_blocked"])
async def test_archived_authorization_does_not_bypass_post_get_fence(change: str) -> None:
    f = DownloadRace()

    async def boundary(check: ArtifactReadCheck) -> None:
        await check()
        await check()

    operation = f.service.download_bounded(
        f.subject, f.identity, 1, max_bytes=len(f.payload), before_read=boundary
    )
    with pytest.raises(_error(change)):
        await f.during_read(operation, change)
    assert f.reads == [("test/private-original-object", len(f.payload))]


@pytest.mark.parametrize("change", ["revoked", "scan_blocked", "storage_unavailable", "too_large"])
async def test_initial_download_rejection_never_invokes_archival_boundary(change: str) -> None:
    f = DownloadRace()
    f.release.set()
    entered = False

    async def boundary(check: ArtifactReadCheck) -> None:
        nonlocal entered
        entered = True
        await check()

    if change != "too_large":
        f.change(change)
    with pytest.raises(ArtifactTooLarge if change == "too_large" else _error(change)):
        await f.service.download_bounded(
            f.subject,
            f.identity,
            1,
            max_bytes=len(f.payload) - (change == "too_large"),
            before_read=boundary,
        )
    assert not entered and not f.reads


class DelayedDownloadRace(DownloadRace):
    def __init__(self) -> None:
        super().__init__()
        self.checking, self.release_check = asyncio.Event(), asyncio.Event()
        self.delay_check = False

    async def get_artifact(self, tenant_id: UUID, artifact_id: UUID) -> ArtifactRecord | None:
        if self.delay_check:
            self.checking.set()
            await self.release_check.wait()
        return await super().get_artifact(tenant_id, artifact_id)


@pytest.mark.parametrize("overlap", [False, True])
async def test_pending_concurrent_check_cannot_finish_after_boundary(overlap: bool) -> None:
    f = DelayedDownloadRace()
    f.release.set()
    pending_checks: list[asyncio.Task[ArtifactReadSource]] = []

    async def boundary(check: ArtifactReadCheck) -> None:
        await check()
        f.delay_check = True

        async def run_pending_check() -> ArtifactReadSource:
            return await check()

        pending_checks.append(asyncio.create_task(run_pending_check()))
        await asyncio.wait_for(f.checking.wait(), 3)
        if overlap:
            with pytest.raises(InvalidMutation):
                await check()
        f.delay_check = False

    operation = asyncio.create_task(
        f.service.download_bounded(
            f.subject, f.identity, 1, max_bytes=len(f.payload), before_read=boundary
        )
    )
    try:
        with pytest.raises(InvalidMutation):
            await asyncio.wait_for(operation, 3)
        assert not f.reads
    finally:
        f.release_check.set()
        results = await asyncio.gather(*pending_checks, return_exceptions=True)
    assert len(results) == 1 and isinstance(results[0], InvalidMutation)
