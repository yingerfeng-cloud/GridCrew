"""ASGI source route composition over explicit Gateway/subject doubles, not native IAM."""

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import cast
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from gridcrew_api.app import _register_exception_handlers
from gridcrew_api.document_source_routes import (
    SourceCredentialResolver,
    register_document_source_routes,
)
from gridcrew_application import AuthenticationMethod, AuthorizationDenied, AuthorizationSubject
from gridcrew_contracts.assembly import AssetScopeContract, AssetVersionContract
from gridcrew_contracts.document_connector import (
    ConnectorDiagnosticReadRequest,
    DocumentReadInput,
    DocumentReadOutput,
)
from gridcrew_domain import ActorType
from gridcrew_tool_gateway.document_connector import ConnectorReadError, ConnectorReadPermit


class Gateway:
    def __init__(self) -> None:
        self.calls = 0
        self.error: Exception | None = None

    async def read_document(
        self, subject: AuthorizationSubject, request: ConnectorDiagnosticReadRequest
    ) -> DocumentReadOutput:
        self.calls += 1
        if self.error:
            raise self.error
        return DocumentReadOutput(
            request_key=request.operation_key,
            receipt_id=uuid4(),
            service_version="gridcrew.synthetic-document-service.v1",
            document_key=request.input.document_key,
            document_version=request.input.document_version,
            checksum=request.input.expected_checksum,
            media_type="text/plain",
            size_bytes=4,
            content_base64="dGVzdA==",
            data_time=datetime.now(UTC),
        )


def fixture() -> tuple[TestClient, Gateway, dict[str, object]]:
    app = FastAPI()
    gateway = Gateway()
    app.state.runtime = SimpleNamespace(document_source_gateway=gateway)
    _register_exception_handlers(app)
    scope = AssetScopeContract(tenant_id=uuid4(), organization_id=uuid4())
    subject = AuthorizationSubject(
        uuid4(),
        ActorType.HUMAN,
        AuthenticationMethod.BROWSER_SESSION,
        scope.tenant_id,
        "software-only",
        "software",
        "a" * 32,
    )

    async def subject_double() -> AuthorizationSubject:
        return subject

    register_document_source_routes(app, subject_double)
    payload = ConnectorDiagnosticReadRequest(
        operation_key="source.software",
        connector=AssetVersionContract(
            kind="connector", scope=scope, object_id=uuid4(), version=1, checksum="a" * 64
        ),
        environment=AssetVersionContract(
            kind="connector_environment",
            scope=scope,
            object_id=uuid4(),
            version=1,
            checksum="b" * 64,
        ),
        input=DocumentReadInput(
            document_key="source.alpha", document_version=1, expected_checksum="c" * 64
        ),
    )
    return TestClient(app), gateway, payload.model_dump(mode="json")


def test_read_delegates_exact_typed_references_to_gateway_and_returns_actual_output() -> None:
    client, gateway, payload = fixture()
    with client:
        response = client.post("/api/v1/connector-document-reads", json=payload)
    assert response.status_code == 200, response.text
    assert response.json()["request_key"] == "source.software"
    assert gateway.calls == 1


def test_gateway_scope_denial_is_preserved() -> None:
    client, gateway, payload = fixture()
    gateway.error = AuthorizationDenied("scope no longer allowed")
    with client:
        response = client.post("/api/v1/connector-document-reads", json=payload)
    assert response.status_code == 403


@pytest.mark.parametrize(
    "reason,visible",
    [
        ("credential_unavailable", "credential_unavailable"),
        ("http://private.invalid/raw-sensitive-value", "connector_read_failure"),
    ],
)
def test_connector_failure_is_finite_and_does_not_echo_private_payload(
    reason: str, visible: str
) -> None:
    client, gateway, payload = fixture()
    gateway.error = ConnectorReadError(reason)
    with client:
        response = client.post("/api/v1/connector-document-reads", json=payload)
    assert response.status_code == 503
    assert visible in response.text
    assert "private.invalid" not in response.text and "raw-sensitive-value" not in response.text


def test_invalid_reference_shape_never_reaches_gateway() -> None:
    client, gateway, payload = fixture()
    payload["environment"] = {"kind": "connector_environment"}
    with client:
        response = client.post("/api/v1/connector-document-reads", json=payload)
    assert response.status_code == 422 and gateway.calls == 0


async def test_credential_resolver_reads_only_its_admitted_reference(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN", "fixture-only")
    resolver = SourceCredentialResolver()
    good = cast(
        ConnectorReadPermit,
        SimpleNamespace(
            target=SimpleNamespace(credential_ref="env:GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN")
        ),
    )
    bad = cast(
        ConnectorReadPermit,
        SimpleNamespace(target=SimpleNamespace(credential_ref="env:UNADMITTED_REFERENCE")),
    )
    assert await resolver.resolve(good) == "fixture-only"
    assert await resolver.resolve(bad) is None
