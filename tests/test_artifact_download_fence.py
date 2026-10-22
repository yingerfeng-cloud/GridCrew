"""Real download and IAM logic over event-gated software storage; not infrastructure proof."""

import pytest
from gridcrew_application import AuthorizationDenied, ResourceNotFound
from gridcrew_application.artifacts import ArtifactContentRejected, ArtifactStorageUnavailable

from tests.fixtures.artifact_download_race import REJECTED_CHANGES, DownloadRace


@pytest.mark.parametrize("bounded", [False, True])
@pytest.mark.parametrize("change", REJECTED_CHANGES)
async def test_download_cannot_release_bytes_after_source_or_permission_changes(
    change: str,
    bounded: bool,
) -> None:
    f = DownloadRace()
    operation = (
        f.service.download_bounded(f.subject, f.identity, 1, max_bytes=len(f.payload))
        if bounded
        else f.service.download(f.subject, f.identity, 1)
    )
    error = (
        AuthorizationDenied
        if change in {"revoked", "membership_removed", "artifact_disabled"}
        else ResourceNotFound
        if change in {"artifact_missing", "version_missing", "storage_unavailable"}
        else ArtifactContentRejected
        if change in {"scan_blocked", "scan_failed"}
        else ArtifactStorageUnavailable
    )
    with pytest.raises(error) as rejected:
        await f.during_read(operation, change)
    assert f.payload.decode() not in str(rejected.value)
    assert "private-original-object" not in str(rejected.value)
    assert f.reads == [("test/private-original-object", len(f.payload) if bounded else None)]
    if change in {"revoked", "membership_removed", "artifact_disabled"}:
        assert f.denials


@pytest.mark.parametrize("bounded", [False, True])
@pytest.mark.parametrize("scan_status", ["clean", "not_scanned"])
@pytest.mark.parametrize("change", ["unchanged", "ordinary_update", "scan_improved"])
async def test_original_version_remains_downloadable_after_unrelated_or_scan_improvements(
    bounded: bool,
    scan_status: str,
    change: str,
) -> None:
    f = DownloadRace(scan_status=scan_status)
    operation = (
        f.service.download_bounded(f.subject, f.identity, 1, max_bytes=len(f.payload))
        if bounded
        else f.service.download(f.subject, f.identity, 1)
    )
    downloaded = await f.during_read(operation, change)
    assert downloaded.content == f.payload
    assert downloaded.filename == f"artifact-{f.identity}-v1.txt"
    assert len(f.reads) == 1 and not f.denials


@pytest.mark.parametrize("bounded", [False, True])
async def test_preexisting_denial_still_prevents_any_object_read(bounded: bool) -> None:
    f = DownloadRace()
    f.enabled = False
    with pytest.raises(AuthorizationDenied):
        if bounded:
            await f.service.download_bounded(f.subject, f.identity, 1, max_bytes=len(f.payload))
        else:
            await f.service.download(f.subject, f.identity, 1)
    assert not f.reads and f.denials
