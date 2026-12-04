"""ASGI source route composition over explicit Gateway/subject doubles, not native IAM."""

import hashlib
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from gridcrew_api.app import _register_exception_handlers
from gridcrew_api.document_source_routes import (
    SourceCredentialResolver,
    register_document_source_routes,
)
from gridcrew_api.document_sources import DocumentSourceService
from gridcrew_api.registry_diagnostic_authority import RegistryDiagnosticAuthority
from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationSubject,
    IdempotencyConflict,
)
from gridcrew_application.connector_environments import ConnectorEnvironmentService
from gridcrew_application.source_reads import SourceReadStore
from gridcrew_contracts.assembly import AssetScopeContract, AssetVersionContract
from gridcrew_contracts.document_connector import (
    ConnectorDiagnosticReadRequest,
    DocumentReadInput,
    DocumentReadOutput,
)
from gridcrew_contracts.source_reads import SourceReadView
from gridcrew_domain import ActorType
from gridcrew_tool_gateway.document_connector import (
    ConnectorReadError,
    ConnectorReadPermit,
    ReadOnlyDocumentGateway,
)


class Gateway:
    def __init__(self) -> None:
        self.calls = 0
        self.error: Exception | None = None
        self.receipt_id = uuid4()
        self.data_time = datetime.now(UTC)

    async def read_document(
        self, subject: AuthorizationSubject, request: ConnectorDiagnosticReadRequest
    ) -> DocumentReadOutput:
        self.calls += 1
        if self.error:
            raise self.error
        return DocumentReadOutput(
            request_key=request.operation_key,
            receipt_id=self.receipt_id,
            service_version="gridcrew.synthetic-document-service.v1",
            document_key=request.input.document_key,
            document_version=request.input.document_version,
            checksum=request.input.expected_checksum,
            media_type="text/plain",
            size_bytes=4,
            content_base64="dGVzdA==",
            data_time=self.data_time,
        )


class Store:
    """In-memory observation double; tests below are not PostgreSQL evidence."""

    def __init__(self) -> None:
        self.records: dict[UUID, SourceReadView] = {}

    async def find_operation(self, tenant: UUID, actor: UUID, key: str) -> SourceReadView | None:
        return next(
            (
                v
                for v in self.records.values()
                if (v.tenant_id, v.actor_id, v.operation_key) == (tenant, actor, key)
            ),
            None,
        )

    async def get(self, tenant: UUID, actor: UUID, identity: UUID) -> SourceReadView | None:
        record = self.records.get(identity)
        return record if record and (record.tenant_id, record.actor_id) == (tenant, actor) else None

    async def recent(
        self, tenant: UUID, actor: UUID, environment: UUID, limit: int
    ) -> tuple[SourceReadView, ...]:
        return tuple(
            v
            for v in self.records.values()
            if (v.tenant_id, v.actor_id, v.environment.object_id) == (tenant, actor, environment)
        )[:limit]

    async def save(self, context: ActorContext, record: SourceReadView) -> SourceReadView:
        prior = await self.find_operation(
            context.tenant_id, context.principal_id, record.operation_key
        )
        if prior:
            if (prior.request_checksum, prior.response_checksum) != (
                record.request_checksum,
                record.response_checksum,
            ):
                raise IdempotencyConflict("Source receipt changed")
            return prior
        self.records[record.id] = record
        return record


def fixture() -> tuple[TestClient, Gateway, dict[str, Any]]:
    app = FastAPI()
    gateway = Gateway()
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
            document_key="source.alpha",
            document_version=1,
            expected_checksum=hashlib.sha256(b"test").hexdigest(),
        ),
    )
    context = ActorContext(
        subject.principal_id,
        subject.actor_type,
        subject.authentication_method,
        subject.tenant_id,
        uuid4(),
        correlation_id="software",
        trace_id="a" * 32,
    )

    async def permit(
        _: AuthorizationSubject, __: ConnectorDiagnosticReadRequest
    ) -> ConnectorReadPermit:
        return cast(ConnectorReadPermit, SimpleNamespace(context=context))

    async def environment(_: AuthorizationSubject, __: object) -> object:
        return SimpleNamespace(
            snapshot=SimpleNamespace(
                definition=SimpleNamespace(connector=SimpleNamespace(reference=payload.connector))
            )
        )

    store = Store()
    environments = SimpleNamespace(get_version=environment, get_environment=environment)
    app.state.runtime = SimpleNamespace(
        document_source_gateway=gateway,
        document_sources=DocumentSourceService(
            cast(RegistryDiagnosticAuthority, SimpleNamespace(require_diagnostic_read=permit)),
            cast(ReadOnlyDocumentGateway, gateway),
            cast(SourceReadStore, store),
            cast(ConnectorEnvironmentService, environments),
        ),
        source_read_store=store,
        source_environments=environments,
    )
    return TestClient(app), gateway, payload.model_dump(mode="json")


def test_read_delegates_exact_typed_references_to_gateway_and_returns_actual_output() -> None:
    client, gateway, payload = fixture()
    with client:
        response = client.post("/api/v1/connector-document-reads", json=payload)
    assert response.status_code == 200, response.text
    assert response.json()["request_key"] == "source.software"
    assert gateway.calls == 1
    assert UUID(response.headers["X-GridCrew-Source-Read-ID"]).int != 0


def test_read_metadata_survives_repeated_reads_without_persisting_source_content() -> None:
    client, gateway, payload = fixture()
    with client:
        first = client.post("/api/v1/connector-document-reads", json=payload)
        repeated = client.post("/api/v1/connector-document-reads", json=payload)
        identity = first.headers["X-GridCrew-Source-Read-ID"]
        assert repeated.headers["X-GridCrew-Source-Read-ID"] == identity
        metadata = client.get(f"/api/v1/connector-document-reads/{identity}")
        recent = client.get(
            "/api/v1/connector-document-reads",
            params={"environment_id": payload["environment"]["object_id"]},
        )
    assert metadata.status_code == recent.status_code == 200
    assert len(recent.json()["items"]) == 1
    assert "content_base64" not in metadata.text and "dGVzdA==" not in metadata.text
    assert gateway.calls == 2  # No persisted bytes are replayed as a source response.


def test_changed_operation_input_is_rejected_before_source_io() -> None:
    client, gateway, payload = fixture()
    with client:
        assert client.post("/api/v1/connector-document-reads", json=payload).status_code == 200
        payload["input"]["document_version"] = 2
        response = client.post("/api/v1/connector-document-reads", json=payload)
    assert response.status_code == 409 and gateway.calls == 1


def test_changed_service_receipt_cannot_overwrite_original_record() -> None:
    client, gateway, payload = fixture()
    with client:
        first = client.post("/api/v1/connector-document-reads", json=payload)
        gateway.receipt_id = uuid4()
        assert client.post("/api/v1/connector-document-reads", json=payload).status_code == 409
        metadata = client.get(
            f"/api/v1/connector-document-reads/{first.headers['X-GridCrew-Source-Read-ID']}"
        )
    assert metadata.json()["receipt_id"] == first.json()["receipt_id"]


def test_history_rechecks_current_source_read_authority_and_bounds_window() -> None:
    client, _, payload = fixture()

    async def denied(_: AuthorizationSubject, __: object) -> object:
        raise AuthorizationDenied("Current source permission removed")

    with client:
        first = client.post("/api/v1/connector-document-reads", json=payload)
        cast(FastAPI, client.app).state.runtime.source_environments.get_version = denied
        assert (
            client.get(
                f"/api/v1/connector-document-reads/{first.headers['X-GridCrew-Source-Read-ID']}"
            ).status_code
            == 403
        )
        params = {"environment_id": payload["environment"]["object_id"]}
        assert client.get("/api/v1/connector-document-reads", params=params).json()["items"] == []
        assert (
            client.get(
                "/api/v1/connector-document-reads", params={**params, "limit": 51}
            ).status_code
            == 422
        )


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
    from gridcrew_tool_gateway.connector_credentials import SyntheticConnectorCredentials

    from tests.fixtures.m3_service_journals import JournalCase

    monkeypatch.setenv("GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN", "fixture-only")
    case = await JournalCase().bind("http://127.0.0.1:18329")
    resolver = SourceCredentialResolver(case.f.service._targets)
    assert SourceCredentialResolver is SyntheticConnectorCredentials
    permit = await case.authority.require_journal_snapshot(case.subject, case.request)
    assert await resolver.resolve(permit) == "fixture-only"
