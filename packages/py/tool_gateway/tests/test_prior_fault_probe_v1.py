"""Actual bounded transport logic, with explicit authority/HTTP doubles and no M3 qualification."""

import hashlib
import json
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import cast
from uuid import uuid4

import httpx
import pytest
from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationSubject,
)
from gridcrew_application.assembly import asset_reference_from_contract
from gridcrew_application.connector_targets import ConnectorTarget
from gridcrew_contracts.assembly import AssetKindValue, AssetScopeContract, AssetVersionContract
from gridcrew_contracts.document_connector import ConnectorDiagnosticReadRequest, DocumentReadInput
from gridcrew_contracts.prior_fault_observations import (
    MAX_PRIOR_FAULT_RESPONSE_BYTES,
    PriorFaultDocumentFailureV1,
    PriorFaultProbeRequestV1,
)
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import AssetScope, DependencyDescriptor, payload_checksum
from gridcrew_domain.registry import DeploymentBinding
from gridcrew_tool_gateway.document_connector import (
    ConnectorReadError,
    ConnectorReadPermit,
    diagnostic_request_digest,
    document_connector_binding,
)
from gridcrew_tool_gateway.platform_tools import PlatformToolPermit
from gridcrew_tool_gateway.prior_fault_probe_v1 import (
    PriorFaultProbeV1,
    prior_fault_probe_binding_v1,
)
from pydantic import ValidationError


class Authority:
    def __init__(self, origin: str = "http://127.0.0.1:18082") -> None:
        tenant, actor, org, workspace = (uuid4() for _ in range(4))
        self.scope = AssetScope(tenant, org, workspace)
        scope = AssetScopeContract.model_validate(self.scope.to_payload())
        self.subject = AuthorizationSubject(
            actor,
            ActorType.HUMAN,
            AuthenticationMethod.BROWSER_SESSION,
            tenant,
            "software-prior-fault",
            "correlation",
            "a" * 32,
        )
        self.context = ActorContext(
            actor,
            ActorType.HUMAN,
            AuthenticationMethod.BROWSER_SESSION,
            tenant,
            uuid4(),
            correlation_id="correlation",
            trace_id="a" * 32,
        )

        def ref(kind: AssetKindValue) -> AssetVersionContract:
            return AssetVersionContract(
                kind=kind, scope=scope, object_id=uuid4(), version=1, checksum="b" * 64
            )

        self.request = PriorFaultProbeRequestV1(
            tool=ref("tool"),
            read=ConnectorDiagnosticReadRequest(
                connector=ref("connector"),
                environment=ref("connector_environment"),
                operation_key="prior-fault." + uuid4().hex,
                input=DocumentReadInput(
                    document_key="file.single", document_version=1, expected_checksum="c" * 64
                ),
            ),
        )

        def descriptor(
            reference: AssetVersionContract,
            binding: DeploymentBinding,
        ) -> DependencyDescriptor:
            return DependencyDescriptor(
                asset_reference_from_contract(reference),
                binding.binding_id,
                binding.implementation_digest,
                binding.input_schema_checksum,
                binding.output_schema_checksum,
            )

        self.tool = PlatformToolPermit(
            self.context,
            descriptor(self.request.tool, prior_fault_probe_binding_v1()),
            payload_checksum(self.request.model_dump(mode="json")),
        )
        self.read = ConnectorReadPermit(
            self.context,
            descriptor(self.request.read.connector, document_connector_binding()),
            asset_reference_from_contract(self.request.read.environment),
            ConnectorTarget("prior-fault.test", self.scope, origin),
            diagnostic_request_digest(self.request.read),
        )
        self.tool_calls = 0
        self.read_calls = 0
        self.change: str | None = None

    async def require_diagnostic_tool(
        self,
        subject: AuthorizationSubject,
        tool: AssetVersionContract,
        request_digest: str,
    ) -> PlatformToolPermit:
        self.tool_calls += 1
        if self.change == "post_denied" and self.tool_calls == 3:
            raise AuthorizationDenied("software revoked")
        return self.tool

    async def require_diagnostic_read(
        self,
        subject: AuthorizationSubject,
        request: ConnectorDiagnosticReadRequest,
    ) -> ConnectorReadPermit:
        self.read_calls += 1
        if self.change == "target" and self.read_calls == 2:
            return replace(
                self.read, target=replace(self.read.target, origin="http://127.0.0.1:18083")
            )
        return self.read


def failure(a: Authority) -> PriorFaultDocumentFailureV1:
    p = a.request.read
    return PriorFaultDocumentFailureV1(
        profile="gridcrew.synthetic-document-fault.v1",
        status=503,
        error="synthetic_document_unavailable",
        request_key=p.operation_key,
        service_version="gridcrew.synthetic-document-service.v1",
        document_key=p.input.document_key,
        document_version=p.input.document_version,
        checksum=p.input.expected_checksum,
        data_time=datetime.now(UTC),
    )


def transport(
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[httpx.Request], httpx.Response],
) -> list[httpx.Request]:
    calls: list[httpx.Request] = []

    def receive(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return handler(request)

    def create(*, retries: int) -> httpx.MockTransport:
        assert retries == 0
        return httpx.MockTransport(receive)

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", create)
    return calls


async def test_one_get_preserves_actual_503_bytes_status_and_three_authority_fences(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a = Authority()
    raw = failure(a).model_dump_json().encode()
    calls = transport(
        monkeypatch,
        lambda _: httpx.Response(
            503, headers={"Content-Type": "application/json"}, stream=httpx.ByteStream(raw)
        ),
    )
    result = await PriorFaultProbeV1(a).probe(a.subject, a.request)
    o = result.observation
    assert (
        result.raw_response == raw
        and o.http_status == 503
        and o.fault_response
        == failure(a).model_copy(
            update={"data_time": cast(PriorFaultDocumentFailureV1, o.fault_response).data_time}
        )
    )
    assert o.response_sha256 == hashlib.sha256(raw).hexdigest() and o.response_bytes == len(raw)
    assert o.outcome == "http_response" and o.response_complete and o.authorization_rechecked
    assert (
        (o.attempts, o.retries) == (1, 0) and a.tool_calls == a.read_calls == 3 and len(calls) == 1
    )
    assert (
        calls[0].method == "GET"
        and calls[0].headers["X-GridCrew-Request-Key"] == a.request.read.operation_key
    )
    assert o.started_at <= o.completed_at
    assert raw.decode() not in repr(result) and "content_base64" not in o.model_dump_json()


@pytest.mark.parametrize("change", ["tool_digest", "connector_digest", "scope", "target", "actor"])
async def test_exact_binding_scope_actor_and_target_changes_prevent_every_send(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    a = Authority()
    if change == "tool_digest":
        a.tool = replace(a.tool, tool=replace(a.tool.tool, implementation_digest="a" * 64))
    elif change == "connector_digest":
        a.read = replace(
            a.read, connector=replace(a.read.connector, implementation_digest="a" * 64)
        )
    elif change == "scope":
        a.read = replace(a.read, target=replace(a.read.target, scope=AssetScope(uuid4())))
    elif change == "actor":
        a.read = replace(a.read, context=replace(a.context, principal_id=uuid4()))
    else:
        a.change = "target"
    calls = transport(monkeypatch, lambda _: (_ for _ in ()).throw(AssertionError("must not send")))
    with pytest.raises(ConnectorReadError):
        await PriorFaultProbeV1(a).probe(a.subject, a.request)
    assert not calls


@pytest.mark.parametrize(
    "mode,reason",
    [
        ("timeout", "timeout"),
        ("transport", "transport_failure"),
        ("oversized", "response_byte_limit"),
        ("post_denied", "authorization_changed"),
        ("wrong_source", "response_contract"),
        ("encoding", "response_encoding"),
    ],
)
async def test_unknown_outcomes_preserve_known_bytes_and_never_retry(
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    reason: str,
) -> None:
    a = Authority()
    raw = failure(a).model_dump_json().encode()
    if mode == "post_denied":
        a.change = mode
    if mode == "wrong_source":
        raw = failure(a).model_copy(update={"document_version": 2}).model_dump_json().encode()
    if mode == "oversized":
        raw = b"x" * (MAX_PRIOR_FAULT_RESPONSE_BYTES + 1)

    def handler(request: httpx.Request) -> httpx.Response:
        if mode == "timeout":
            raise httpx.ReadTimeout("private source error", request=request)
        if mode == "transport":
            raise httpx.ConnectError("private source error", request=request)
        return httpx.Response(
            503,
            headers={
                "Content-Type": "application/json",
                "Content-Encoding": "gzip" if mode == "encoding" else "identity",
            },
            stream=httpx.ByteStream(raw),
        )

    calls = transport(monkeypatch, handler)
    result = await PriorFaultProbeV1(a).probe(a.subject, a.request)
    o = result.observation
    assert o.outcome == "unknown" and o.unknown_reason == reason and o.fault_response is None
    assert len(calls) == 1 and o.response_bytes <= MAX_PRIOR_FAULT_RESPONSE_BYTES
    assert o.response_sha256 == hashlib.sha256(result.raw_response).hexdigest()
    assert "private source error" not in o.model_dump_json()


@pytest.mark.parametrize("missing", ["profile", "status", "error"])
async def test_missing_physical_fault_fields_are_unknown_not_filled_by_defaults(
    monkeypatch: pytest.MonkeyPatch,
    missing: str,
) -> None:
    a = Authority()
    body = failure(a).model_dump(mode="json")
    body.pop(missing)
    raw = json.dumps(body).encode()
    calls = transport(
        monkeypatch,
        lambda _: httpx.Response(
            503, headers={"Content-Type": "application/json"}, stream=httpx.ByteStream(raw)
        ),
    )
    result = await PriorFaultProbeV1(a).probe(a.subject, a.request)
    assert result.observation.outcome == "unknown"
    assert result.observation.unknown_reason == "response_contract"
    assert result.observation.fault_response is None and result.raw_response == raw
    assert len(calls) == 1


async def test_captured_nonfault_http_status_is_not_reported_as_a_503(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a = Authority()
    calls = transport(monkeypatch, lambda _: httpx.Response(200, stream=httpx.ByteStream(b"{}")))
    result = await PriorFaultProbeV1(a).probe(a.subject, a.request)
    assert (
        result.observation.http_status == 200
        and result.observation.fault_response is None
        and len(calls) == 1
    )


async def test_contract_rejects_client_supplied_raw_response_and_request_scope_mismatch() -> None:
    a = Authority()
    with pytest.raises(ValidationError):
        PriorFaultProbeRequestV1.model_validate(
            {**a.request.model_dump(), "raw_response": "invented"}
        )
    wrong = a.request.read.connector.model_copy(
        update={"scope": AssetScopeContract(tenant_id=uuid4())}
    )
    with pytest.raises(ValidationError):
        PriorFaultProbeRequestV1.model_validate(
            {
                **a.request.model_dump(),
                "read": a.request.read.model_copy(update={"connector": wrong}),
            }
        )


@pytest.mark.parametrize("registry_scope", ["workspace", "organization"])
async def test_real_temporary_http_503_uses_original_credentials_resolver_and_journal(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    registry_scope: str,
) -> None:
    """Loopback software fixture; not a registered M3 observation or real IAM proof."""
    import threading

    from gridcrew_application.connector_targets import ConnectorTargetCatalog
    from gridcrew_contracts.service_journals import DocumentJournalEntry
    from gridcrew_testing.m3_documents import make_server
    from gridcrew_testing.m3_fault_documents import FaultDocumentStoreV1, FaultDocumentVersionV1
    from gridcrew_testing.m3_fences import AdmissionFenceStore
    from gridcrew_testing.m3_journals import JournalStore
    from gridcrew_tool_gateway.connector_credentials import SyntheticConnectorCredentials

    content = b'{"records":[{"value":1}]}'
    checksum = hashlib.sha256(content).hexdigest()
    store = FaultDocumentStoreV1(
        tmp_path / "fault-source",
        create=True,
        faults=(FaultDocumentVersionV1("file.single", 1, checksum),),
    )
    prepared = tmp_path / "synthetic.json"
    prepared.write_text(
        json.dumps(
            {
                "status": "software_preparation_not_frozen_not_run",
                "fixtures": [
                    {
                        "provenance": "local_synthetic_preparation",
                        "fixture_key": "file.single",
                        "version": 1,
                        "media_type": "application/json",
                        "content_utf8": content.decode(),
                        "byte_length": len(content),
                        "checksum": checksum,
                        "data_time": "2026-10-31T00:00:00Z",
                    }
                ],
            }
        )
    )
    store.import_preparation(prepared)
    a = Authority()
    owner = str(uuid4())
    source_scope = a.scope
    journals = JournalStore(store, a.scope.to_payload(), exclusive_owner=owner)
    fences = AdmissionFenceStore(journals, owner)
    server = make_server(store, "software-probe-token", journals=journals, fences=fences)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        origin = f"http://127.0.0.1:{server.server_port}"
        # Update the actual target/input versions before constructing any permit digest.
        a = Authority(origin)
        # The HTTP service identity and Gateway target use the same exact source scope.
        a.scope = source_scope
        scope = AssetScopeContract.model_validate(journals._scope)
        subject = replace(a.subject, tenant_id=a.scope.tenant_id)
        a.subject = subject
        a.context = replace(a.context, tenant_id=a.scope.tenant_id)
        registry = (
            scope.model_copy(update={"workspace_id": None})
            if registry_scope == "organization"
            else scope
        )
        tool = a.request.tool.model_copy(update={"scope": registry})
        read = a.request.read.model_copy(
            update={
                "connector": a.request.read.connector.model_copy(update={"scope": registry}),
                "environment": a.request.read.environment.model_copy(update={"scope": scope}),
                "input": a.request.read.input.model_copy(update={"expected_checksum": checksum}),
            }
        )
        a.request = PriorFaultProbeRequestV1(tool=tool, read=read)
        binding = prior_fault_probe_binding_v1()
        connector = document_connector_binding()
        a.tool = PlatformToolPermit(
            a.context,
            DependencyDescriptor(
                asset_reference_from_contract(tool),
                binding.binding_id,
                binding.implementation_digest,
                binding.input_schema_checksum,
                binding.output_schema_checksum,
            ),
            payload_checksum(a.request.model_dump(mode="json")),
        )
        target = ConnectorTarget(
            "prior-fault.test",
            a.scope,
            origin,
            credential_ref="env:GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN",
        )
        a.read = ConnectorReadPermit(
            a.context,
            DependencyDescriptor(
                asset_reference_from_contract(read.connector),
                connector.binding_id,
                connector.implementation_digest,
                connector.input_schema_checksum,
                connector.output_schema_checksum,
            ),
            asset_reference_from_contract(read.environment),
            target,
            diagnostic_request_digest(read),
        )
        monkeypatch.setenv("GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN", "software-probe-token")
        capture = await PriorFaultProbeV1(
            a, SyntheticConnectorCredentials(ConnectorTargetCatalog((target,)))
        ).probe(a.subject, a.request)
        assert (
            capture.observation.http_status == 503
            and capture.observation.outcome == "http_response"
        )
        assert (
            cast(PriorFaultDocumentFailureV1, capture.observation.fault_response).document_key
            == "file.single"
        )
        with store.connect() as c:
            rows = c.execute("SELECT * FROM journal").fetchall()
        assert len(rows) == 1
        row = dict(rows[0])
        row["document_version"] = row.pop("version")
        row["receipt_sha256"] = None
        journal = DocumentJournalEntry.model_validate(row)
        assert (
            journal.status == 503 and journal.receipt_id is None and journal.receipt_sha256 is None
        )
        assert journal.request_key == capture.observation.operation_key
        assert (
            capture.observation.started_at
            <= journal.observed_at
            <= capture.observation.completed_at
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        assert not thread.is_alive()


def organization_registry(a: Authority) -> None:
    """Mirror actual org Registry dependencies and workspace Environment/target."""
    scope = AssetScopeContract.model_validate(a.scope.to_payload()).model_copy(
        update={"workspace_id": None}
    )
    a.request = a.request.model_copy(
        update={
            "tool": a.request.tool.model_copy(update={"scope": scope}),
            "read": a.request.read.model_copy(
                update={"connector": a.request.read.connector.model_copy(update={"scope": scope})}
            ),
        }
    )
    refresh_permit_references(a)


def refresh_permit_references(a: Authority) -> None:
    a.tool = replace(
        a.tool,
        tool=replace(a.tool.tool, reference=asset_reference_from_contract(a.request.tool)),
        request_digest=payload_checksum(a.request.model_dump(mode="json")),
    )
    a.read = replace(
        a.read,
        connector=replace(
            a.read.connector, reference=asset_reference_from_contract(a.request.read.connector)
        ),
        environment=asset_reference_from_contract(a.request.read.environment),
        request_digest=diagnostic_request_digest(a.request.read),
    )


@pytest.mark.parametrize(
    "change",
    [
        "tool_tenant",
        "tool_organization",
        "tool_workspace",
        "connector_tenant",
        "connector_organization",
        "connector_workspace",
        "environment_tenant",
        "environment_organization",
        "environment_workspace",
        "target_tenant",
        "target_organization",
        "target_workspace",
        "actor",
        "actor_type",
        "authentication_method",
        "tool_request_digest",
        "read_request_digest",
        "tool_digest",
        "connector_digest",
    ],
)
async def test_org_registry_workspace_environment_retains_every_send_guard(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    a = Authority()
    organization_registry(a)
    if change.startswith(("tool_", "connector_", "environment_")) and change.rsplit("_", 1)[-1] in {
        "tenant",
        "organization",
        "workspace",
    }:
        part, field = change.rsplit("_", 1)
        reference = a.request.tool if part == "tool" else getattr(a.request.read, part)
        replacement = reference.model_copy(
            update={"scope": reference.scope.model_copy(update={field + "_id": uuid4()})}
        )
        a.request = (
            a.request.model_copy(update={"tool": replacement})
            if part == "tool"
            else a.request.model_copy(
                update={"read": a.request.read.model_copy(update={part: replacement})}
            )
        )
        refresh_permit_references(a)
    elif change.startswith("target_"):
        field = change.removeprefix("target_") + "_id"
        a.read = replace(
            a.read,
            target=replace(a.read.target, scope=replace(a.read.target.scope, **{field: uuid4()})),
        )
    elif change == "actor":
        a.read = replace(a.read, context=replace(a.context, principal_id=uuid4()))
    elif change == "actor_type":
        a.read = replace(a.read, context=replace(a.context, actor_type=ActorType.SERVICE))
    elif change == "authentication_method":
        a.read = replace(
            a.read,
            context=replace(a.context, authentication_method=AuthenticationMethod.SERVICE_BEARER),
        )
    elif change == "tool_request_digest":
        a.tool = replace(a.tool, request_digest="a" * 64)
    elif change == "read_request_digest":
        a.read = replace(a.read, request_digest="a" * 64)
    elif change == "tool_digest":
        a.tool = replace(a.tool, tool=replace(a.tool.tool, implementation_digest="a" * 64))
    else:
        assert change == "connector_digest"
        a.read = replace(
            a.read, connector=replace(a.read.connector, implementation_digest="a" * 64)
        )
    calls = transport(monkeypatch, lambda _: (_ for _ in ()).throw(AssertionError("must not send")))
    with pytest.raises((ConnectorReadError, ValidationError)):
        await PriorFaultProbeV1(a).probe(a.subject, a.request)
    assert not calls
