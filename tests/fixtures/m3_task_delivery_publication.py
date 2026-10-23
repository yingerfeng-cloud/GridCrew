"""Actual complete result graph and M1 uploads; Task source SQL/native/blob are doubles."""

from collections.abc import Callable
from typing import cast
from uuid import UUID, uuid5

import pytest
from gridcrew_application.model_call_identity import model_call_key, model_request_hash
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.task_agent_inputs import TaskAgentInputManifest
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.models import (
    ArtifactVersion,
    Principal,
    Task,
    TaskInputArtifact,
    Workspace,
)
from gridcrew_persistence.task_agent_delivery_publication import SqlTaskAgentDeliveryPublisher
from gridcrew_persistence.task_delivery_authorizations import SqlTaskDeliveryAuthorizations
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_delivery import DeliveryFixture, delivery_fixture
from tests.fixtures.m3_model_messages import MessageFixture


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
    sessions.rows[Principal] = [sessions.actor]
    workspace = f.f.workspace
    sessions.rows[Workspace] = [
        Workspace(
            id=workspace.id,
            tenant_id=workspace.tenant_id,
            organization_id=workspace.organization_id,
            status=workspace.status,
        )
    ]
    assert f.outputs._delivery is not None
    return SqlTaskAgentDeliveryPublisher(
        cast(async_sessionmaker[AsyncSession], sessions),
        f.outputs._delivery,
        f.outputs,
        sessions.f.authorization,
        sessions.f.collector,
        f.artifacts,
        authorizations=SqlTaskDeliveryAuthorizations(
            cast(async_sessionmaker[AsyncSession], sessions),
            sessions.f.authorization,
            sessions.f.collector,
            f.blobs,
            environment="test",
        ),
    )


def install_delivery_input_sources(monkeypatch: pytest.MonkeyPatch) -> Callable[[Task], None]:
    """Bind the original input digest before decisions; retain that same source on SQL Task."""
    original = MessageFixture.rebind
    manifests: dict[UUID, TaskAgentInputManifest] = {}

    def rebind(m: MessageFixture) -> None:
        original(m)
        old = m.request
        manifest = TaskAgentInputManifest(
            purpose=old.context.purpose,
            employee_id=m.release.employee_id,
            execution_principal_id=old.context.actor_principal_id,
            evaluation_context_id=(
                uuid5(old.context.owner_id, "software-delivery-source")
                if old.context.purpose != "formal"
                else None
            ),
            goal_input=m.references[0],
            sources=m.references[1:],
        )
        semantic = ModelCallInputs.model_validate(
            {
                **old.model_dump(exclude={"call_key", "request_hash", "budget_reservation_id"}),
                "context": old.context.model_copy(
                    update={"input_digest": payload_checksum(manifest.model_dump(mode="json"))}
                ),
            }
        )
        m.request = ModelCallRequest(
            **semantic.model_dump(),
            call_key=model_call_key(semantic),
            request_hash=model_request_hash(semantic),
            budget_reservation_id=old.budget_reservation_id,
        )
        manifests[old.context.owner_id] = manifest

    monkeypatch.setattr(MessageFixture, "rebind", rebind)

    def retain(task: Task) -> None:
        manifest = manifests[task.id].model_dump(mode="json")
        assert payload_checksum(manifest) == task.input_digest
        task.input_manifest = manifest

    return retain


async def publication_fixture(
    monkeypatch: pytest.MonkeyPatch, *, multiple: bool = False
) -> tuple[DeliveryFixture, SqlTaskAgentDeliveryPublisher]:
    retain = install_delivery_input_sources(monkeypatch)
    d = await delivery_fixture(monkeypatch, multiple=multiple)
    retain(d.f.f.f.f.task)
    return d, attach_publication(d)
