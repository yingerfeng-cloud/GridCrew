"""Actual complete result graph and M1 uploads; Task source SQL/native/blob are doubles."""

from typing import cast

import pytest
from gridcrew_persistence.models import ArtifactVersion, TaskInputArtifact
from gridcrew_persistence.task_agent_delivery_publication import SqlTaskAgentDeliveryPublisher
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_delivery import DeliveryFixture, delivery_fixture


def attach_publication(d: DeliveryFixture) -> SqlTaskAgentDeliveryPublisher:
    f = d.f
    c = d.request.decision.inputs.context
    sessions = f.f.f
    # The primary source is an original actual fixture input, not a seeded output or receipt.
    source = d.request.decision.inputs.input_references[0]
    version = f.store.versions[source.artifact_id, source.artifact_version]
    sessions.rows[TaskInputArtifact] = [
        TaskInputArtifact(
            tenant_id=c.scope.tenant_id,
            task_id=c.owner_id,
            artifact_id=source.artifact_id,
            artifact_version=source.artifact_version,
            input_role="primary",
        )
    ]
    sessions.rows[ArtifactVersion] = [
        ArtifactVersion(
            tenant_id=c.scope.tenant_id,
            artifact_id=source.artifact_id,
            version=source.artifact_version,
            checksum=version.checksum,
            size_bytes=version.size_bytes,
            media_type=version.media_type,
            storage_status=version.storage_status,
            scan_status=version.scan_status,
        )
    ]
    sessions.f.task.version = 1
    assert f.outputs._delivery is not None
    return SqlTaskAgentDeliveryPublisher(
        cast(async_sessionmaker[AsyncSession], sessions),
        f.outputs._delivery,
        f.outputs,
        sessions.f.authorization,
        sessions.f.collector,
        f.artifacts,
    )


async def publication_fixture(
    monkeypatch: pytest.MonkeyPatch, *, multiple: bool = False
) -> tuple[DeliveryFixture, SqlTaskAgentDeliveryPublisher]:
    d = await delivery_fixture(monkeypatch, multiple=multiple)
    return d, attach_publication(d)
