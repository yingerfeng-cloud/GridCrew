"""Actual ASGI download and service; auth/database/blob boundaries are software doubles."""

import httpx
import pytest
from gridcrew_api import create_app
from gridcrew_api.app import _platform_subject

from apps.api.tests.test_app import FakeRuntime, settings
from tests.fixtures.artifact_download_race import REJECTED_CHANGES, DownloadRace


@pytest.mark.parametrize("change", REJECTED_CHANGES)
async def test_http_download_rejects_changed_authority_or_source_before_any_content(
    change: str,
) -> None:
    f = DownloadRace()
    runtime = FakeRuntime()
    runtime.artifacts, runtime.authorization = f.service, f.authorization
    app = create_app(settings(), runtime_override=runtime)
    app.dependency_overrides[_platform_subject] = lambda: f.subject
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app),
            base_url="http://software.invalid",
        ) as client:
            response = await f.during_read(
                client.get(f"/api/v1/artifacts/{f.identity}/versions/1/content"),
                change,
            )
    expected = (
        403
        if change in {"revoked", "membership_removed", "artifact_disabled"}
        else 404
        if change in {"artifact_missing", "version_missing", "storage_unavailable"}
        else 422
        if change in {"scan_blocked", "scan_failed"}
        else 503
    )
    assert response.status_code == expected
    assert f.payload not in response.content
    assert "private-original-object" not in response.text
    assert "Content-Disposition" not in response.headers
    assert "X-Checksum-SHA256" not in response.headers
    assert len(f.reads) == 1


async def test_http_download_keeps_safe_attachment_headers_for_the_original_version() -> None:
    f = DownloadRace(scan_status="not_scanned")
    runtime = FakeRuntime()
    runtime.artifacts, runtime.authorization = f.service, f.authorization
    app = create_app(settings(), runtime_override=runtime)
    app.dependency_overrides[_platform_subject] = lambda: f.subject
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app),
            base_url="http://software.invalid",
        ) as client:
            response = await f.during_read(
                client.get(f"/api/v1/artifacts/{f.identity}/versions/1/content"),
                "ordinary_update",
            )
    assert response.status_code == 200 and response.content == f.payload
    assert response.headers["Cache-Control"] == "no-store, private"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert (
        response.headers["Content-Disposition"]
        == f'attachment; filename="artifact-{f.identity}-v1.txt"'
    )
    assert f.version is not None and response.headers["X-Checksum-SHA256"] == f.version.checksum
    assert len(f.reads) == 1 and not f.denials
