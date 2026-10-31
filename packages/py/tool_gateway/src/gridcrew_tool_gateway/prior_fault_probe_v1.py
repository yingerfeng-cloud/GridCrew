"""One authorized bounded diagnostic GET, preserving non-200 bytes; never retries or publishes."""

import asyncio
import hashlib
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from importlib.resources import files
from typing import Protocol

import httpx
from gridcrew_application import AuthorizationSubject
from gridcrew_application.assembly import asset_reference_from_contract
from gridcrew_application.registry_resolution import scope_allows
from gridcrew_contracts.assembly import AssetScopeContract, AssetVersionContract
from gridcrew_contracts.document_connector import ConnectorDiagnosticReadRequest
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.prior_fault_observations import (
    MAX_PRIOR_FAULT_RESPONSE_BYTES,
    PRIOR_FAULT_TOOL_BINDING_V1,
    PriorFaultDocumentFailureV1,
    PriorFaultObservationV1,
    PriorFaultProbeRequestV1,
    PriorFaultUnknownReason,
    prior_fault_observation_identity,
)
from gridcrew_domain.assembly import AssetKind, payload_checksum
from gridcrew_domain.registry import DeploymentBinding

from gridcrew_tool_gateway.document_connector import (
    ConnectorCredentialResolver,
    ConnectorReadError,
    ConnectorReadPermit,
    diagnostic_request_digest,
    document_connector_binding,
)
from gridcrew_tool_gateway.platform_tools import PlatformToolPermit


class PriorFaultProbeAuthority(Protocol):
    async def require_diagnostic_tool(
        self, subject: AuthorizationSubject, tool: AssetVersionContract, request_digest: str
    ) -> PlatformToolPermit: ...
    async def require_diagnostic_read(
        self, subject: AuthorizationSubject, request: ConnectorDiagnosticReadRequest
    ) -> ConnectorReadPermit: ...


@dataclass(frozen=True, slots=True)
class PriorFaultProbeCapture:
    observation: PriorFaultObservationV1
    raw_response: bytes = field(repr=False)

    def __post_init__(self) -> None:
        if (
            type(self.raw_response) is not bytes
            or len(self.raw_response) != self.observation.response_bytes
            or hashlib.sha256(self.raw_response).hexdigest() != self.observation.response_sha256
        ):
            raise ValueError("Prior fault capture differs from its actual raw bytes")


def prior_fault_probe_binding_v1() -> DeploymentBinding:
    sources = [
        {
            "path": package + "/" + name,
            "sha256": hashlib.sha256(files(package).joinpath(name).read_bytes()).hexdigest(),
        }
        for package, name in (
            ("gridcrew_contracts", "prior_fault_observations.py"),
            ("gridcrew_contracts", "assembly.py"),
            ("gridcrew_contracts", "document_connector.py"),
            ("gridcrew_contracts", "json_values.py"),
            ("gridcrew_domain", "assembly.py"),
            ("gridcrew_domain", "registry.py"),
            ("gridcrew_application", "assembly.py"),
            ("gridcrew_application", "registry_resolution.py"),
            ("gridcrew_tool_gateway", "platform_tools.py"),
            ("gridcrew_tool_gateway", "prior_fault_probe_v1.py"),
            ("gridcrew_tool_gateway", "registry_diagnostic_authority.py"),
            ("gridcrew_tool_gateway", "document_connector.py"),
            ("gridcrew_application", "connector_targets.py"),
        )
    ]
    return DeploymentBinding(
        AssetKind.TOOL,
        PRIOR_FAULT_TOOL_BINDING_V1,
        payload_checksum({"binding_id": PRIOR_FAULT_TOOL_BINDING_V1, "sources": sources}),
        payload_checksum(PriorFaultProbeRequestV1.model_json_schema()),
        payload_checksum(PriorFaultObservationV1.model_json_schema()),
    )


def prior_fault_probe_dependencies_v1() -> dict[
    tuple[AssetKind, str], tuple[tuple[AssetKind, str], ...]
]:
    b = document_connector_binding()
    return {(AssetKind.TOOL, PRIOR_FAULT_TOOL_BINDING_V1): ((AssetKind.CONNECTOR, b.binding_id),)}


class PriorFaultProbeV1:
    def __init__(
        self,
        authority: PriorFaultProbeAuthority,
        credentials: ConnectorCredentialResolver | None = None,
    ) -> None:
        self._authority, self._credentials = authority, credentials

    async def _authorize(
        self, subject: AuthorizationSubject, request: PriorFaultProbeRequestV1, digest: str
    ) -> tuple[PlatformToolPermit, ConnectorReadPermit]:
        async with asyncio.timeout(30):
            tool = await self._authority.require_diagnostic_tool(subject, request.tool, digest)
            read = await self._authority.require_diagnostic_read(subject, request.read)
        expected = prior_fault_probe_binding_v1()
        connector = document_connector_binding()
        for context in (tool.context, read.context):
            if (
                context.tenant_id,
                context.principal_id,
                context.actor_type,
                context.authentication_method,
            ) != (
                subject.tenant_id,
                subject.principal_id,
                subject.actor_type,
                subject.authentication_method,
            ):
                raise ConnectorReadError("prior_fault_actor_witness_mismatch")
        if (
            tool.tool.reference != asset_reference_from_contract(request.tool)
            or tool.request_digest != digest
            or (
                tool.tool.binding_id,
                tool.tool.implementation_digest,
                tool.tool.input_schema_checksum,
                tool.tool.output_schema_checksum,
            )
            != (
                expected.binding_id,
                expected.implementation_digest,
                expected.input_schema_checksum,
                expected.output_schema_checksum,
            )
            or read.connector.reference != asset_reference_from_contract(request.read.connector)
            or read.environment != asset_reference_from_contract(request.read.environment)
            or read.request_digest != diagnostic_request_digest(request.read)
            or (
                read.connector.binding_id,
                read.connector.implementation_digest,
                read.connector.input_schema_checksum,
                read.connector.output_schema_checksum,
            )
            != (
                connector.binding_id,
                connector.implementation_digest,
                connector.input_schema_checksum,
                connector.output_schema_checksum,
            )
            or read.target.scope.tenant_id != subject.tenant_id
            or not scope_allows(read.environment.scope, read.target.scope)
            or any(
                not scope_allows(read.target.scope, ref.scope)
                for ref in (tool.tool.reference, read.connector.reference)
            )
        ):
            raise ConnectorReadError("prior_fault_authorization_witness_mismatch")
        return tool, read

    async def probe(
        self, subject: AuthorizationSubject, request: PriorFaultProbeRequestV1
    ) -> PriorFaultProbeCapture:
        request = PriorFaultProbeRequestV1.model_validate_json(
            request.model_dump_json(), strict=True
        )
        digest = payload_checksum(request.model_dump(mode="json"))
        first = await self._authorize(subject, request, digest)
        permit = first[1]
        credential = None
        if permit.target.credential_ref is not None:
            if self._credentials is None:
                raise ConnectorReadError("credential_unavailable")
            async with asyncio.timeout(30):
                credential = await self._credentials.resolve(permit)
            if (
                not credential
                or len(credential) > 8192
                or re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", credential) is None
            ):
                raise ConnectorReadError("credential_unavailable")
        second = await self._authorize(subject, request, digest)
        if (first[0].tool, first[1].connector, first[1].environment, first[1].target) != (
            second[0].tool,
            second[1].connector,
            second[1].environment,
            second[1].target,
        ):
            raise ConnectorReadError("prior_fault_target_changed_before_send")
        headers = {
            "X-GridCrew-Request-Key": request.read.operation_key,
            "Accept": "application/json",
            "Accept-Encoding": "identity",
        }
        if credential is not None:
            headers["Authorization"] = "Bearer " + credential
        target = second[1].target
        url = (
            target.origin
            + "/v1/documents/"
            + request.read.input.document_key
            + "/versions/"
            + str(request.read.input.document_version)
        )
        raw = bytearray()
        status = None
        media = None
        complete = False
        reason: PriorFaultUnknownReason | None = None
        started = datetime.now(UTC)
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
                    status = response.status_code
                    media = response.headers.get("Content-Type")
                    if media is not None:
                        media = media[:128] or None
                    if response.headers.get("Content-Encoding", "identity") != "identity":
                        reason = "response_encoding"
                    async for chunk in response.aiter_raw():
                        remaining = MAX_PRIOR_FAULT_RESPONSE_BYTES - len(raw)
                        raw.extend(chunk[:remaining])
                        if len(chunk) > remaining:
                            reason = "response_byte_limit"
                            break
                    else:
                        complete = True
        except (TimeoutError, httpx.TimeoutException):
            reason = "timeout"
        except httpx.RequestError:
            reason = "transport_failure"
        completed = datetime.now(UTC)
        rechecked = False
        try:
            last = await self._authorize(subject, request, digest)
            rechecked = (second[0].tool, second[1].connector, second[1].environment, target) == (
                last[0].tool,
                last[1].connector,
                last[1].environment,
                last[1].target,
            )
        except Exception:
            # Post-response failures retain physical bytes, but grant no qualified observation.
            rechecked = False
        if not rechecked:
            reason = "authorization_changed"
        fault = None
        if status == 503 and complete and reason is None:
            if media is None or media.split(";", 1)[0] != "application/json":
                reason = "response_type"
            else:
                try:
                    fault = PriorFaultDocumentFailureV1.model_validate(
                        decode_json(bytes(raw), max_bytes=MAX_PRIOR_FAULT_RESPONSE_BYTES)
                    )
                    if (
                        fault.request_key,
                        fault.document_key,
                        fault.document_version,
                        fault.checksum,
                    ) != (
                        request.read.operation_key,
                        request.read.input.document_key,
                        request.read.input.document_version,
                        request.read.input.expected_checksum,
                    ):
                        raise ValueError("source identity")
                except ValueError:
                    reason = "response_contract"
                    fault = None
        tool_digest = second[0].tool.implementation_digest
        connector_digest = second[1].connector.implementation_digest
        assert isinstance(tool_digest, str) and isinstance(connector_digest, str)
        observation = PriorFaultObservationV1(
            id=prior_fault_observation_identity(subject.tenant_id, request.read.operation_key),
            tenant_id=subject.tenant_id,
            actor_principal_id=subject.principal_id,
            scope=AssetScopeContract.model_validate(target.scope.to_payload()),
            operation_key=request.read.operation_key,
            request=request,
            request_checksum=digest,
            tool_implementation_digest=tool_digest,
            connector_implementation_digest=connector_digest,
            target_checksum=target.checksum,
            started_at=started,
            completed_at=completed,
            outcome="http_response" if reason is None and complete and rechecked else "unknown",
            http_status=status,
            response_sha256=hashlib.sha256(raw).hexdigest(),
            response_bytes=len(raw),
            response_media_type=media,
            response_complete=complete,
            authorization_rechecked=rechecked,
            unknown_reason=reason,
            fault_response=fault,
        )
        return PriorFaultProbeCapture(observation, bytes(raw))
