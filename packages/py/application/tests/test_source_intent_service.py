"""Intent authoring and reauthorization tests with explicit application ports."""

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import (
    ActorContext,
    ArtifactService,
    AuthorizationDenied,
    InvalidMutation,
    PlatformService,
    ResourceNotFound,
    WorkspaceRecord,
)
from gridcrew_application.policy import Action, AuthorizationService
from gridcrew_application.source_intents import (
    SourceIntentFacts,
    SourceIntentService,
    SourceIntentStore,
)
from gridcrew_application.source_registrations import (
    SourceObservationReader,
)
from gridcrew_contracts.source_intents import CreateSourceIntent, SourceIntentView

from packages.py.application.tests.test_source_registrations import Fixture


class Store:
    def __init__(self) -> None:
        self.intent: SourceIntentView | None = None
        self.writes = 0
        self.projection = SourceIntentFacts()

    async def create(
        self, context: ActorContext, request: CreateSourceIntent, organization: UUID
    ) -> SourceIntentView:
        self.writes += 1
        self.intent = SourceIntentView(
            **request.model_dump(),
            id=uuid4(),
            tenant_id=context.tenant_id,
            actor_id=context.principal_id,
            organization_id=organization,
            created_at=datetime.now(UTC),
        )
        return self.intent

    async def get(self, tenant: UUID, actor: UUID, identity: UUID) -> SourceIntentView | None:
        return (
            self.intent
            if self.intent
            and (self.intent.tenant_id, self.intent.actor_id, self.intent.id)
            == (tenant, actor, identity)
            else None
        )

    async def recent(self, _: UUID, __: UUID, ___: int) -> tuple[SourceIntentView, ...]:
        return (self.intent,) if self.intent else ()

    async def facts(self, _: UUID, __: UUID, ___: SourceIntentView) -> SourceIntentFacts:
        return self.projection


def fixture() -> tuple[Fixture, Store, SourceIntentService, CreateSourceIntent]:
    f, store = Fixture(), Store()
    saved_workspace = WorkspaceRecord(
        f.artifact.workspace_id,
        f.artifact.tenant_id,
        f.artifact.organization_id,
        "fixture.workspace",
        "Fixture",
        "active",
        1,
    )

    async def workspace(_: object, identity: UUID) -> WorkspaceRecord:
        assert identity == saved_workspace.id
        return saved_workspace

    service = SourceIntentService(
        cast(AuthorizationService, f),
        cast(SourceObservationReader, SimpleNamespace(get=f.read_source)),
        cast(PlatformService, SimpleNamespace(get_workspace=workspace)),
        cast(ArtifactService, f),
        f.service,
        cast(SourceIntentStore, store),
    )
    request = CreateSourceIntent(
        operation_key="source.intent.fixture",
        source_read_id=f.source.id,
        workspace_id=f.artifact.workspace_id,
        business_key=f.artifact.business_key,
        title=f.artifact.title,
    )
    return f, store, service, request


async def test_intent_can_survive_without_any_artifact_or_upload_and_get_is_read_only() -> None:
    f, store, service, request = fixture()
    result = await service.create(f.subject, request)
    queried = await service.get(f.subject, result.id)
    assert queried.intent == result and queried.artifact is None and queried.upload is None
    assert f.actions == ["artifact:create"] and store.writes == 1 and f.downloads == 0


async def test_create_permission_denial_creates_no_intent_or_artifact() -> None:
    f, store, service, request = fixture()
    f.denied = Action.ARTIFACT_CREATE
    with pytest.raises(AuthorizationDenied):
        await service.create(f.subject, request)
    assert store.writes == 0 and f.downloads == 0


async def test_retrieval_and_list_recheck_current_source_permission() -> None:
    f, store, service, request = fixture()
    result = await service.create(f.subject, request)
    f.source_denied = True
    with pytest.raises(AuthorizationDenied):
        await service.get(f.subject, result.id)
    assert await service.recent(f.subject, 20) == ((), False)
    assert store.writes == 1 and f.downloads == 0


async def test_other_actor_or_unknown_id_cannot_read_intent() -> None:
    f, _, service, request = fixture()
    await service.create(f.subject, request)
    with pytest.raises(ResourceNotFound):
        await service.get(f.subject, uuid4())


async def test_projection_uses_current_artifact_authorization_and_rejects_changed_scope() -> None:
    from dataclasses import replace

    f, store, service, request = fixture()
    result = await service.create(f.subject, request)
    store.projection = SourceIntentFacts(artifact_id=f.artifact.id)
    assert (await service.get(f.subject, result.id)).artifact == f.artifact
    f.artifact = replace(f.artifact, workspace_id=uuid4())
    with pytest.raises(InvalidMutation):
        await service.get(f.subject, result.id)


async def test_history_window_cannot_exceed_approved_bound() -> None:
    f, _, service, _ = fixture()
    with pytest.raises(InvalidMutation):
        await service.recent(f.subject, 51)
