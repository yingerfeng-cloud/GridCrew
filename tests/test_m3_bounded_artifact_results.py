"""Bounded runtime download uses the existing S3 bounded adapter over an explicit client double."""

import hashlib
import io
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from gridcrew_application import (
    ActorContext,
    ArtifactRecord,
    ArtifactService,
    AuthorizationDecision,
    AuthorizationDenied,
    AuthorizationService,
    InvalidMutation,
)
from gridcrew_application.artifacts import (
    ArtifactObjectStore,
    ArtifactStorageUnavailable,
    ArtifactStore,
    ArtifactTooLarge,
    ArtifactVersionRecord,
)
from gridcrew_config import Settings
from gridcrew_object_store.s3 import S3ObjectStore
from pydantic import SecretStr

from tests.fixtures.m3_agent_decisions import DecisionFixture


@pytest.mark.parametrize(
    "case", ["valid", "metadata_limit", "object_limit", "corrupt", "denied", "no_bounded_adapter"]
)
async def test_bounded_download_rejects_oversized_or_untrusted_objects_without_unbounded_fallback(
    case: str,
) -> None:
    data = b'{"count":1}'
    calls: list[object] = []
    streams: list[io.BytesIO] = []
    read_sizes: list[int] = []

    class Stream(io.BytesIO):
        def read(self, size: int | None = -1) -> bytes:
            read_sizes.append(-1 if size is None else size)
            return super().read(size)

    class Client:
        def get_object(self, **kwargs: object) -> dict[str, object]:
            calls.append(kwargs)
            payload = (
                data
                if case not in {"object_limit", "corrupt"}
                else (data * 100 if case == "object_limit" else b"x" * len(data))
            )
            body = Stream(payload)
            streams.append(body)
            return {"Body": body, "ContentLength": len(payload)}

    subject = DecisionFixture().subject
    context = ActorContext(
        subject.principal_id,
        subject.actor_type,
        subject.authentication_method,
        subject.tenant_id,
        uuid4(),
        correlation_id="software",
        trace_id="software",
    )
    identity, organization, workspace = uuid4(), uuid4(), uuid4()
    artifact = ArtifactRecord(
        identity, subject.tenant_id, organization, workspace, "software", "Software", "active", 1, 1
    )
    version = ArtifactVersionRecord(
        identity,
        1,
        "software/output",
        hashlib.sha256(data).hexdigest(),
        len(data),
        "application/json",
        "available",
        "clean",
        subject.principal_id,
    )
    store = SimpleNamespace(
        get_artifact=AsyncMock(return_value=artifact), get_version=AsyncMock(return_value=version)
    )
    authorization = SimpleNamespace(
        authorize=AsyncMock(
            return_value=(context, AuthorizationDecision(case != "denied", (), "software"))
        )
    )
    blob = (
        S3ObjectStore(
            Settings(
                database_url=SecretStr("postgresql+asyncpg://offline/offline"),
                s3_access_key=SecretStr("test-access"),
                s3_secret_key=SecretStr("test-secret"),
            ),
            client=cast(Any, Client()),
        )
        if case != "no_bounded_adapter"
        else SimpleNamespace()
    )
    service = ArtifactService(
        cast(AuthorizationService, authorization),
        cast(ArtifactStore, store),
        cast(ArtifactObjectStore, blob),
        environment="test",
        max_upload_bytes=1024,
    )
    if case == "valid":
        result = await service.download_bounded(subject, identity, 1, max_bytes=len(data))
        assert result.content == data
    else:
        with pytest.raises((ArtifactStorageUnavailable, ArtifactTooLarge, AuthorizationDenied)):
            await service.download_bounded(
                subject,
                identity,
                1,
                max_bytes=len(data) - 1 if case == "metadata_limit" else len(data),
            )
    assert all(stream.closed for stream in streams)
    if case in {"metadata_limit", "denied", "no_bounded_adapter"}:
        assert not calls
    if case == "object_limit":
        assert not read_sizes
    assert all(0 < size <= len(data) + 1 for size in read_sizes)


@pytest.mark.parametrize("limit", [0, -1, 262145, True])
async def test_invalid_runtime_download_limits_never_read_storage(limit: int) -> None:
    untouched = SimpleNamespace()
    service = ArtifactService(
        cast(AuthorizationService, untouched),
        cast(ArtifactStore, untouched),
        cast(ArtifactObjectStore, untouched),
        environment="test",
        max_upload_bytes=1024,
    )
    with pytest.raises(InvalidMutation):
        await service.download_bounded(DecisionFixture().subject, uuid4(), 1, max_bytes=limit)
