from __future__ import annotations

import hashlib
from collections.abc import AsyncIterator

import pytest
from gridcrew_application import (
    ArtifactContentRejected,
    ArtifactMediaTypeRejected,
    ArtifactTooLarge,
    validate_artifact_upload,
)


async def chunks(*values: bytes) -> AsyncIterator[bytes]:
    for value in values:
        yield value


@pytest.mark.parametrize(
    ("filename", "media_type", "payload"),
    [
        ("result.txt", "text/plain", "电网报告".encode()),
        ("result.json", "application/json", b'{"status":"ok"}'),
        ("result.pdf", "application/pdf", b"%PDF-1.7\ncontent"),
    ],
)
async def test_upload_validation_streams_allowed_content(
    filename: str, media_type: str, payload: bytes
) -> None:
    result = await validate_artifact_upload(
        filename=filename,
        media_type=media_type,
        chunks=chunks(payload[:3], payload[3:]),
        expected_checksum=hashlib.sha256(payload).hexdigest(),
        max_bytes=1024,
    )

    assert result.content == payload
    assert result.size_bytes == len(payload)
    assert result.checksum == hashlib.sha256(payload).hexdigest()


@pytest.mark.parametrize("filename", ["../report.txt", "folder/report.txt", "folder\\report.txt"])
async def test_upload_validation_rejects_path_like_filenames(filename: str) -> None:
    with pytest.raises(ArtifactContentRejected, match="basename"):
        await validate_artifact_upload(
            filename=filename,
            media_type="text/plain",
            chunks=chunks(b"safe"),
            expected_checksum=None,
            max_bytes=1024,
        )


@pytest.mark.parametrize(
    ("filename", "media_type", "payload"),
    [
        ("report.pdf", "application/pdf", b"not a PDF"),
        ("report.json", "application/json", b"{broken"),
        ("report.txt", "text/plain", b"\xff"),
        ("report.exe", "application/octet-stream", b"binary"),
        ("report.txt", "application/json", b"{}"),
    ],
)
async def test_upload_validation_rejects_disguised_or_unsupported_content(
    filename: str, media_type: str, payload: bytes
) -> None:
    with pytest.raises(ArtifactMediaTypeRejected):
        await validate_artifact_upload(
            filename=filename,
            media_type=media_type,
            chunks=chunks(payload),
            expected_checksum=None,
            max_bytes=1024,
        )


async def test_upload_validation_rejects_empty_oversize_and_wrong_checksum() -> None:
    with pytest.raises(ArtifactContentRejected, match="empty"):
        await validate_artifact_upload(
            filename="empty.txt",
            media_type="text/plain",
            chunks=chunks(b""),
            expected_checksum=None,
            max_bytes=10,
        )
    with pytest.raises(ArtifactTooLarge):
        await validate_artifact_upload(
            filename="large.txt",
            media_type="text/plain",
            chunks=chunks(b"12345", b"67890", b"x"),
            expected_checksum=None,
            max_bytes=10,
        )
    with pytest.raises(ArtifactContentRejected, match="checksum"):
        await validate_artifact_upload(
            filename="wrong.txt",
            media_type="text/plain",
            chunks=chunks(b"content"),
            expected_checksum="0" * 64,
            max_bytes=10,
        )
