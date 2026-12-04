"""Read-only diagnostic Gateway path over a bounded, non-redirecting synthetic HTTP adapter."""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from importlib.resources import files
from typing import Protocol

import httpx
from gridcrew_application import ActorContext, AuthorizationSubject
from gridcrew_application.assembly import asset_reference_from_contract
from gridcrew_application.connector_targets import DOCUMENT_CONNECTOR_BINDING, ConnectorTarget
from gridcrew_application.gateways import StructuredOutputError, StructuredOutputValidator
from gridcrew_application.registry_resolution import scope_allows
from gridcrew_contracts.document_connector import (
    ConnectorDiagnosticReadRequest,
    DocumentReadInput,
    DocumentReadOutput,
)
from gridcrew_domain.assembly import (
    AssetKind,
    AssetVersionReference,
    DependencyDescriptor,
    payload_checksum,
)
from gridcrew_domain.registry import DeploymentBinding


class ConnectorReadError(ValueError):
    """Expose only finite reason codes, never a URL, credential, server body or HTTP exception."""


@dataclass(frozen=True, slots=True)
class ConnectorReadPermit:
    context: ActorContext
    connector: DependencyDescriptor
    environment: AssetVersionReference
    target: ConnectorTarget
    request_digest: str


class ConnectorReadAuthority(Protocol):
    async def require_diagnostic_read(
        self, subject: AuthorizationSubject, request: ConnectorDiagnosticReadRequest
    ) -> ConnectorReadPermit:
        """Reauthorize current versions, target and diagnostic action from server facts."""
        ...


class ConnectorCredentialResolver(Protocol):
    async def resolve(self, permit: ConnectorReadPermit) -> str | None:
        """Resolve only the admitted synthetic reference; no value in snapshots or receipts."""
        ...


def diagnostic_request_digest(request: ConnectorDiagnosticReadRequest) -> str:
    return payload_checksum(request.model_dump(mode="json"))


def document_connector_binding() -> DeploymentBinding:
    package = files("gridcrew_tool_gateway")
    contracts = files("gridcrew_contracts")
    applications = files("gridcrew_application")
    digest = payload_checksum(
        {
            "binding_id": DOCUMENT_CONNECTOR_BINDING,
            "sources": [
                {"path": name, "sha256": hashlib.sha256(source.read_bytes()).hexdigest()}
                for name, source in (
                    ("gateway/document_connector.py", package.joinpath("document_connector.py")),
                    (
                        "contracts/document_connector.py",
                        contracts.joinpath("document_connector.py"),
                    ),
                    (
                        "application/connector_targets.py",
                        applications.joinpath("connector_targets.py"),
                    ),
                    ("application/gateways.py", applications.joinpath("gateways.py")),
                )
            ],
        }
    )
    return DeploymentBinding(
        AssetKind.CONNECTOR,
        DOCUMENT_CONNECTOR_BINDING,
        digest,
        payload_checksum(DocumentReadInput.model_json_schema()),
        payload_checksum(DocumentReadOutput.model_json_schema()),
    )


class ReadOnlyDocumentGateway:
    """Diagnostic entry only; formal/evaluation ToolCall lifecycle is added in S4."""

    def __init__(
        self,
        authority: ConnectorReadAuthority,
        credentials: ConnectorCredentialResolver | None = None,
    ) -> None:
        self._authority, self._credentials = authority, credentials
        self._validator = StructuredOutputValidator(
            DocumentReadOutput,
            schema_key="gridcrew.synthetic.documents.output.v1",
            max_bytes=98304,
        )

    async def read_document(
        self, subject: AuthorizationSubject, request: ConnectorDiagnosticReadRequest
    ) -> DocumentReadOutput:
        permit = await self._authority.require_diagnostic_read(subject, request)
        expected = document_connector_binding()
        descriptor = permit.connector
        if (
            permit.context.tenant_id != subject.tenant_id
            or permit.context.principal_id != subject.principal_id
            or permit.context.actor_type != subject.actor_type
            or permit.context.authentication_method != subject.authentication_method
            or descriptor.reference != asset_reference_from_contract(request.connector)
            or permit.environment != asset_reference_from_contract(request.environment)
            or permit.request_digest != diagnostic_request_digest(request)
            or permit.target.scope.tenant_id != subject.tenant_id
            or not scope_allows(permit.environment.scope, permit.target.scope)
            or not scope_allows(permit.environment.scope, descriptor.reference.scope)
            or descriptor.binding_id != expected.binding_id
            or descriptor.implementation_digest != expected.implementation_digest
            or descriptor.input_schema_checksum != expected.input_schema_checksum
            or descriptor.output_schema_checksum != expected.output_schema_checksum
        ):
            raise ConnectorReadError("authorization_witness_mismatch")
        credential = (
            await self._credentials.resolve(permit)
            if permit.target.credential_ref is not None and self._credentials is not None
            else None
        )
        return (
            await _read_document_http(
                permit.target, request.operation_key, request.input, credential, self._validator
            )
        ).output


@dataclass(frozen=True, slots=True)
class DocumentHttpObservation:
    output: DocumentReadOutput = field(repr=False)
    raw_response: bytes = field(repr=False)
    observed_at: datetime


async def _read_document_http(
    target: ConnectorTarget,
    operation_key: str,
    request: DocumentReadInput,
    credential: str | None,
    validator: StructuredOutputValidator[DocumentReadOutput],
) -> DocumentHttpObservation:
    """Private bounded transport shared by separately authorized entry points."""
    headers = {
        "X-GridCrew-Request-Key": operation_key,
        "Accept": "application/json",
        "Accept-Encoding": "identity",
    }
    if target.credential_ref is not None:
        if (
            not credential
            or len(credential) > 8192
            or re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", credential) is None
        ):
            raise ConnectorReadError("credential_unavailable")
        headers["Authorization"] = "Bearer " + credential
    url = (
        target.origin
        + "/v1/documents/"
        + request.document_key
        + "/versions/"
        + str(request.document_version)
    )
    try:
        async with asyncio.timeout(target.request_timeout_seconds):
            async with (
                httpx.AsyncClient(
                    trust_env=False,
                    follow_redirects=False,
                    timeout=httpx.Timeout(10, connect=5),
                    transport=httpx.AsyncHTTPTransport(retries=0),
                ) as client,
                client.stream("GET", url, headers=headers) as response,
            ):
                if response.status_code != 200:
                    raise ConnectorReadError("connector_http_failure")
                if response.headers.get("Content-Encoding", "identity") != "identity":
                    raise ConnectorReadError("unsupported_response_encoding")
                if response.headers.get("Content-Type", "").split(";", 1)[0] != "application/json":
                    raise ConnectorReadError("unsupported_response_type")
                raw = bytearray()
                async for chunk in response.aiter_raw():
                    if len(raw) + len(chunk) > 98304:
                        raise ConnectorReadError("response_byte_limit")
                    raw.extend(chunk)
            output = validator.validate(bytes(raw)).value
    except (TimeoutError, httpx.TimeoutException):
        raise ConnectorReadError("connector_timeout") from None
    except httpx.RequestError:
        raise ConnectorReadError("connector_transport_failure") from None
    except StructuredOutputError:
        raise ConnectorReadError("connector_output_contract") from None
    try:
        content = base64.b64decode(output.content_base64, validate=True)
    except (ValueError, binascii.Error):
        raise ConnectorReadError("connector_content_encoding") from None
    if (
        output.request_key != operation_key
        or output.document_key != request.document_key
        or output.document_version != request.document_version
        or output.checksum != request.expected_checksum
        or len(content) != output.size_bytes
        or hashlib.sha256(content).hexdigest() != output.checksum
    ):
        raise ConnectorReadError("connector_receipt_mismatch")
    return DocumentHttpObservation(output, bytes(raw), datetime.now(UTC))
