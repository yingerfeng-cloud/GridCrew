"""Real loopback HTTP transport; fixture authority/references are not SQL/OIDC/S4 qualification."""

from __future__ import annotations

import base64
import hashlib
import json
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from uuid import uuid4

import pytest
from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationSubject,
)
from gridcrew_application.assembly import asset_reference_from_contract
from gridcrew_application.connector_targets import ConnectorTarget
from gridcrew_contracts.assembly import AssetScopeContract, AssetVersionContract
from gridcrew_contracts.document_connector import ConnectorDiagnosticReadRequest, DocumentReadInput
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import AssetScope, DependencyDescriptor
from gridcrew_tool_gateway.document_connector import (
    ConnectorReadError,
    ConnectorReadPermit,
    ReadOnlyDocumentGateway,
    diagnostic_request_digest,
    document_connector_binding,
)

pytestmark = pytest.mark.integration
CONTENT = b"Synthetic independent HTTP document: cite its pinned version.\n"
SHA = hashlib.sha256(CONTENT).hexdigest()


@dataclass
class Service:
    server: ThreadingHTTPServer
    journal: list[dict[str, object]]
    mode: str = "valid"
    credential_seen: bool = False

    @property
    def origin(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}"


@pytest.fixture
def service() -> Iterator[Service]:
    owner: Service

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            key = self.headers.get("X-GridCrew-Request-Key", "missing")
            owner.credential_seen = self.headers.get("Authorization") == "Bearer fixture-only"
            owner.journal.append({"method": self.command, "path": self.path, "request_key": key})
            body: dict[str, Any] = {
                "request_key": key,
                "receipt_id": str(uuid4()),
                "service_version": "gridcrew.synthetic-document-service.v1",
                "document_key": "document.v1",
                "document_version": 1,
                "checksum": SHA,
                "media_type": "text/plain",
                "size_bytes": len(CONTENT),
                "content_base64": base64.b64encode(CONTENT).decode(),
                "data_time": datetime.now(UTC).isoformat(),
            }
            status, content_type, encoding = 200, "application/json", "identity"
            if owner.mode == "redirect":
                status = 302
            elif owner.mode == "http_failure":
                status = 503
            elif owner.mode == "timeout":
                time.sleep(1.2)
            elif owner.mode == "request_key":
                body["request_key"] = "different.request"
            elif owner.mode == "document_key":
                body["document_key"] = "another.document"
            elif owner.mode == "document_version":
                body["document_version"] = 2
            elif owner.mode == "checksum":
                body["checksum"] = "0" * 64
            elif owner.mode == "content_checksum":
                body["content_base64"] = base64.b64encode(b"x" * len(CONTENT)).decode()
            elif owner.mode == "size":
                body["size_bytes"] += 1
            elif owner.mode == "base64":
                body["content_base64"] = "####"
            elif owner.mode == "schema":
                body["document_version"] = True
            elif owner.mode == "content_type":
                content_type = "text/plain"
            elif owner.mode == "encoding":
                encoding = "gzip"
            raw = json.dumps(body).encode()
            if owner.mode == "oversize":
                raw = b"x" * 100000
            elif owner.mode == "duplicate_key":
                raw = b'{"receipt_id":null,"receipt_id":null}'
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Encoding", encoding)
            self.send_header("Content-Length", str(len(raw)))
            if status == 302:
                self.send_header("Location", owner.origin + "/must-not-follow")
            self.end_headers()
            try:
                self.wfile.write(raw)
            except (BrokenPipeError, ConnectionResetError):
                pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = False
    owner = Service(server, [])
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.02))
    thread.start()
    try:
        yield owner
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
        assert not thread.is_alive()


class FixtureAuthority:
    """Software authority fixture only. Production must load current SQL grants and references."""

    def __init__(self, permit: ConnectorReadPermit) -> None:
        self.permit = permit
        self.calls = 0
        self.denied = False

    async def require_diagnostic_read(
        self, subject: AuthorizationSubject, request: ConnectorDiagnosticReadRequest
    ) -> ConnectorReadPermit:
        self.calls += 1
        if self.denied:
            raise AuthorizationDenied("diagnostic read denied by fixture authority")
        return self.permit


def authorized_case(
    service: Service,
) -> tuple[AuthorizationSubject, ConnectorDiagnosticReadRequest, FixtureAuthority]:
    tenant, actor, organization, workspace = (uuid4() for _ in range(4))
    scope = AssetScope(tenant, organization, workspace)
    contract_scope = AssetScopeContract(
        tenant_id=tenant, organization_id=organization, workspace_id=workspace
    )
    subject = AuthorizationSubject(
        actor,
        ActorType.HUMAN,
        AuthenticationMethod.BROWSER_SESSION,
        tenant,
        "fixture.authority",
        "correlation",
        "a" * 32,
    )
    connector = AssetVersionContract(
        kind="connector", scope=contract_scope, object_id=uuid4(), version=1, checksum="b" * 64
    )
    environment = AssetVersionContract(
        kind="connector_environment",
        scope=contract_scope,
        object_id=uuid4(),
        version=1,
        checksum="c" * 64,
    )
    request = ConnectorDiagnosticReadRequest(
        operation_key="read." + uuid4().hex,
        connector=connector,
        environment=environment,
        input=DocumentReadInput(
            document_key="document.v1", document_version=1, expected_checksum=SHA
        ),
    )
    binding = document_connector_binding()
    permit = ConnectorReadPermit(
        ActorContext(
            actor,
            ActorType.HUMAN,
            AuthenticationMethod.BROWSER_SESSION,
            tenant,
            uuid4(),
            correlation_id="correlation",
            trace_id="a" * 32,
        ),
        DependencyDescriptor(
            asset_reference_from_contract(connector),
            binding.binding_id,
            binding.implementation_digest,
            binding.input_schema_checksum,
            binding.output_schema_checksum,
        ),
        asset_reference_from_contract(environment),
        ConnectorTarget("fixture.target.v1", scope, service.origin),
        diagnostic_request_digest(request),
    )
    return subject, request, FixtureAuthority(permit)


async def test_real_read_has_matching_source_bytes_and_one_server_request(service: Service) -> None:
    subject, request, authority = authorized_case(service)
    result = await ReadOnlyDocumentGateway(authority).read_document(subject, request)
    assert base64.b64decode(result.content_base64) == CONTENT and result.checksum == SHA
    assert result.request_key == request.operation_key and result.document_version == 1
    assert authority.calls == 1 and len(service.journal) == 1
    assert service.journal[0] == {
        "method": "GET",
        "path": "/v1/documents/document.v1/versions/1",
        "request_key": request.operation_key,
    }


@pytest.mark.parametrize(
    ("mode", "reason"),
    [
        ("redirect", "connector_http_failure"),
        ("http_failure", "connector_http_failure"),
        ("timeout", "connector_timeout"),
        ("request_key", "connector_receipt_mismatch"),
        ("document_key", "connector_receipt_mismatch"),
        ("document_version", "connector_receipt_mismatch"),
        ("checksum", "connector_receipt_mismatch"),
        ("content_checksum", "connector_receipt_mismatch"),
        ("size", "connector_receipt_mismatch"),
        ("base64", "connector_content_encoding"),
        ("schema", "connector_output_contract"),
        ("duplicate_key", "connector_output_contract"),
        ("content_type", "unsupported_response_type"),
        ("encoding", "unsupported_response_encoding"),
        ("oversize", "response_byte_limit"),
    ],
)
async def test_bad_response_is_rejected_without_hidden_retry(
    service: Service,
    mode: str,
    reason: str,
) -> None:
    subject, request, authority = authorized_case(service)
    service.mode = mode
    authority.permit = replace(
        authority.permit, target=replace(authority.permit.target, request_timeout_seconds=1)
    )
    with pytest.raises(ConnectorReadError, match="^" + reason + "$") as error:
        await ReadOnlyDocumentGateway(authority).read_document(subject, request)
    assert service.origin not in str(error.value) and len(service.journal) == 1


@pytest.mark.parametrize("case", ["actor", "tenant", "digest", "environment", "binding", "target"])
async def test_inconsistent_authorization_witness_makes_zero_requests(
    service: Service,
    case: str,
) -> None:
    subject, request, authority = authorized_case(service)
    permit = authority.permit
    if case == "actor":
        permit = replace(permit, context=replace(permit.context, principal_id=uuid4()))
    elif case == "tenant":
        permit = replace(permit, context=replace(permit.context, tenant_id=uuid4()))
    elif case == "digest":
        permit = replace(permit, request_digest="0" * 64)
    elif case == "environment":
        permit = replace(permit, environment=replace(permit.environment, version=2))
    elif case == "binding":
        permit = replace(
            permit, connector=replace(permit.connector, implementation_digest="0" * 64)
        )
    else:
        permit = replace(permit, target=replace(permit.target, scope=AssetScope(uuid4())))
    authority.permit = permit
    with pytest.raises(ConnectorReadError, match="authorization_witness_mismatch"):
        await ReadOnlyDocumentGateway(authority).read_document(subject, request)
    assert service.journal == []


async def test_denied_authority_makes_zero_requests(service: Service) -> None:
    subject, request, authority = authorized_case(service)
    authority.denied = True
    with pytest.raises(AuthorizationDenied):
        await ReadOnlyDocumentGateway(authority).read_document(subject, request)
    assert service.journal == []


class FixtureCredentialResolver:
    def __init__(self, value: str | None) -> None:
        self.value = value

    async def resolve(self, permit: ConnectorReadPermit) -> str | None:
        return self.value


@pytest.mark.parametrize("credential", [None, "bad\r\nheader", "bad\x00header", "汉字", "x" * 8193])
async def test_unavailable_or_invalid_credential_is_not_sent(
    service: Service,
    credential: str | None,
) -> None:
    subject, request, authority = authorized_case(service)
    authority.permit = replace(
        authority.permit,
        target=replace(
            authority.permit.target, credential_ref="env:GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN"
        ),
    )
    with pytest.raises(ConnectorReadError, match="credential_unavailable"):
        await ReadOnlyDocumentGateway(
            authority, FixtureCredentialResolver(credential)
        ).read_document(subject, request)
    assert service.journal == []


async def test_admitted_credential_is_resolved_without_entering_receipt(service: Service) -> None:
    subject, request, authority = authorized_case(service)
    authority.permit = replace(
        authority.permit,
        target=replace(
            authority.permit.target, credential_ref="env:GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN"
        ),
    )
    result = ReadOnlyDocumentGateway(authority, FixtureCredentialResolver("fixture-only"))
    # Keep the configured credential value out of output and service journal.
    output = await result.read_document(subject, request)
    assert service.credential_seen and "fixture-only" not in output.model_dump_json()
    assert "fixture-only" not in json.dumps(service.journal)


async def test_process_proxy_configuration_cannot_redirect_read(
    service: Service,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("NO_PROXY", "")
    subject, request, authority = authorized_case(service)
    result = await ReadOnlyDocumentGateway(authority).read_document(subject, request)
    assert result.checksum == SHA and len(service.journal) == 1
