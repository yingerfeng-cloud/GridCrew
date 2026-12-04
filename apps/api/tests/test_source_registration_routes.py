"""Provenance HTTP contracts with explicit service/subject doubles, not native IAM."""

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import cast
from uuid import UUID, uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from gridcrew_api.app import _register_exception_handlers
from gridcrew_api.document_source_routes import register_document_source_routes
from gridcrew_application import (
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationSubject,
    ResourceNotFound,
)
from gridcrew_application.source_registrations import SourceRegistrationService
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.source_registrations import RegisterSourceRequest, SourceRegistrationView
from gridcrew_domain import ActorType


class Service:
    def __init__(self, subject: AuthorizationSubject) -> None:
        self.subject = subject
        self.calls = 0
        self.denied = False
        self.result: SourceRegistrationView | None = None

    async def register(
        self, subject: AuthorizationSubject, request: RegisterSourceRequest
    ) -> SourceRegistrationView:
        assert subject == self.subject
        self.calls += 1
        if self.denied:
            raise AuthorizationDenied("Source permission revoked")
        self.result = SourceRegistrationView(
            id=uuid4(),
            tenant_id=subject.tenant_id,
            organization_id=uuid4(),
            workspace_id=uuid4(),
            actor_id=subject.principal_id,
            source_read_id=request.source_read_id,
            artifact=request.artifact,
            evidence_id=uuid4(),
            evidence_verification_status="verified",
            link_id=uuid4(),
            link_status="active",
            created_at=datetime.now(UTC),
        )
        return self.result

    async def get(self, subject: AuthorizationSubject, identity: UUID) -> SourceRegistrationView:
        assert subject == self.subject
        if self.result is None or self.result.id != identity:
            raise ResourceNotFound("Source registration not found")
        return self.result


def fixture() -> tuple[TestClient, Service, RegisterSourceRequest]:
    app = FastAPI()
    subject = AuthorizationSubject(
        uuid4(),
        ActorType.HUMAN,
        AuthenticationMethod.BROWSER_SESSION,
        uuid4(),
        "software",
        "software",
        "a" * 32,
    )
    service = Service(subject)
    app.state.runtime = SimpleNamespace(
        source_registrations=cast(SourceRegistrationService, service)
    )

    async def subject_double() -> AuthorizationSubject:
        return subject

    register_document_source_routes(app, subject_double)
    _register_exception_handlers(app)
    return (
        TestClient(app),
        service,
        RegisterSourceRequest(
            source_read_id=uuid4(),
            artifact=PayloadReference(artifact_id=uuid4(), artifact_version=1, checksum="a" * 64),
        ),
    )


def test_post_uses_authenticated_subject_and_exact_server_references() -> None:
    client, service, payload = fixture()
    with client:
        result = client.post(
            "/api/v1/connector-source-registrations", json=payload.model_dump(mode="json")
        )
        assert result.status_code == 200 and service.calls == 1
        assert result.json()["source_read_id"] == str(payload.source_read_id)
        assert (
            client.get(f"/api/v1/connector-source-registrations/{result.json()['id']}").json()
            == result.json()
        )
        assert client.get(f"/api/v1/connector-source-registrations/{uuid4()}").status_code == 404


def test_client_verified_flag_is_rejected_before_service_mutation() -> None:
    client, service, payload = fixture()
    with client:
        result = client.post(
            "/api/v1/connector-source-registrations",
            json={**payload.model_dump(mode="json"), "verified": True},
        )
    assert result.status_code == 422 and service.calls == 0


def test_service_denial_is_not_converted_to_success() -> None:
    client, service, payload = fixture()
    service.denied = True
    with client:
        result = client.post(
            "/api/v1/connector-source-registrations", json=payload.model_dump(mode="json")
        )
    assert result.status_code == 403 and service.result is None
