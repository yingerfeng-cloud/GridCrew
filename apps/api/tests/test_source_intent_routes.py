"""Intent route contract/session composition with explicit service/subject doubles."""

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import cast
from uuid import UUID, uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from gridcrew_api.app import _register_exception_handlers
from gridcrew_api.source_intent_routes import register_source_intent_routes
from gridcrew_application import (
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationSubject,
    ResourceNotFound,
)
from gridcrew_application.source_intents import SourceIntentProjection, SourceIntentService
from gridcrew_contracts.source_intents import CreateSourceIntent, SourceIntentView
from gridcrew_domain import ActorType


class Service:
    def __init__(self) -> None:
        self.calls = 0
        self.denied = False

    async def create(
        self, subject: AuthorizationSubject, request: CreateSourceIntent
    ) -> SourceIntentView:
        self.calls += 1
        if self.denied:
            raise AuthorizationDenied("Current authoring permission denied")
        return SourceIntentView(
            **request.model_dump(),
            id=uuid4(),
            tenant_id=subject.tenant_id,
            actor_id=subject.principal_id,
            organization_id=uuid4(),
            created_at=datetime.now(UTC),
        )

    async def recent(
        self, _: AuthorizationSubject, __: int
    ) -> tuple[tuple[SourceIntentProjection, ...], bool]:
        return (), False

    async def get(self, _: AuthorizationSubject, __: UUID) -> SourceIntentProjection:
        raise ResourceNotFound("Unknown intent")


def fixture() -> tuple[TestClient, Service, CreateSourceIntent]:
    app, service = FastAPI(), Service()
    app.state.runtime = SimpleNamespace(source_intents=cast(SourceIntentService, service))

    async def subject() -> AuthorizationSubject:
        return AuthorizationSubject(
            uuid4(),
            ActorType.HUMAN,
            AuthenticationMethod.BROWSER_SESSION,
            uuid4(),
            "software",
            "software",
            "a" * 32,
        )

    register_source_intent_routes(app, subject)
    _register_exception_handlers(app)
    payload = CreateSourceIntent(
        operation_key="source.fixture",
        source_read_id=uuid4(),
        workspace_id=uuid4(),
        business_key="fixture.source",
        title="Source",
    )
    return TestClient(app), service, payload


def test_intent_inputs_are_typed_and_list_lookup_is_bounded() -> None:
    client, service, payload = fixture()
    with client:
        result = client.post(
            "/api/v1/connector-source-intents", json=payload.model_dump(mode="json")
        )
        assert result.status_code == 200 and service.calls == 1
        assert (
            result.json()["operation_key"] == payload.operation_key and "state" not in result.json()
        )
        assert client.get("/api/v1/connector-source-intents").json() == {
            "items": [],
            "has_more": False,
        }
        assert client.get("/api/v1/connector-source-intents?limit=51").status_code == 422
        assert client.get(f"/api/v1/connector-source-intents/{uuid4()}").status_code == 404


def test_client_completion_flag_is_not_an_intent_input() -> None:
    client, service, payload = fixture()
    with client:
        result = client.post(
            "/api/v1/connector-source-intents",
            json={**payload.model_dump(mode="json"), "completed": True},
        )
    assert result.status_code == 422 and service.calls == 0


def test_current_authoring_denial_is_preserved() -> None:
    client, service, payload = fixture()
    service.denied = True
    with client:
        result = client.post(
            "/api/v1/connector-source-intents", json=payload.model_dump(mode="json")
        )
    assert result.status_code == 403
