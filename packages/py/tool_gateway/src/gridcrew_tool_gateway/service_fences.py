"""Explicit exclusive fixture sealing through current whole-source Gateway authority."""

import asyncio
import hashlib
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.resources import files

import httpx
from gridcrew_application import AuthorizationSubject
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.service_fences import ServiceAdmissionSeal, ServiceFenceRequest
from gridcrew_contracts.service_journals import JournalDiagnosticRequest, JournalPageInput
from gridcrew_domain.assembly import payload_checksum

from gridcrew_tool_gateway.document_connector import ConnectorCredentialResolver
from gridcrew_tool_gateway.service_journals import JournalReadAuthority, ReadOnlyJournalGateway


class ServiceFenceError(ValueError):
    """Finite diagnostics; no target address, secret or response text."""


def source_fence_verifier_checksum() -> str:
    return payload_checksum(
        {
            f"{package}/{name}": hashlib.sha256(
                files(package).joinpath(name).read_bytes()
            ).hexdigest()
            for package, names in (
                (
                    "gridcrew_tool_gateway",
                    (
                        "service_fences.py",
                        "service_journals.py",
                        "registry_diagnostic_authority.py",
                        "document_connector.py",
                    ),
                ),
                ("gridcrew_contracts", ("service_fences.py", "evaluation_journal_fences.py")),
            )
            for name in names
        }
    )


@dataclass(frozen=True, slots=True)
class ServiceSealObservation:
    value: ServiceAdmissionSeal
    raw_response: bytes
    observed_at: datetime
    verifier_checksum: str


class ExclusiveSourceFenceGateway:
    def __init__(
        self,
        authority: JournalReadAuthority,
        credentials: ConnectorCredentialResolver | None = None,
    ) -> None:
        self._authority, self._credentials = authority, credentials

    async def seal(
        self, subject: AuthorizationSubject, request: ServiceFenceRequest
    ) -> ServiceSealObservation:
        request = ServiceFenceRequest.model_validate(request.model_dump())
        # This private control uses the existing entire-source diagnostic grant;
        # it is never an Agent capability. The service additionally requires its
        # opt-in, immutable exclusive owner and permits no reopening or takeover.
        diagnostic = JournalDiagnosticRequest(
            connector=request.connector,
            environment=request.environment,
            input=JournalPageInput(
                request_key=request.input.request_key,
                expected_instance_id=request.input.expected_instance_id,
            ),
        )
        permit = await self._authority.require_journal_snapshot(subject, diagnostic)
        ReadOnlyJournalGateway._permit(subject, diagnostic, permit)
        if request.input.expected_scope.model_dump(mode="json") != permit.target.scope.to_payload():
            raise ServiceFenceError("source_fence_requested_scope_mismatch")
        credential = (
            await self._credentials.resolve(permit)
            if permit.target.credential_ref is not None and self._credentials is not None
            else None
        )
        headers = {
            "Accept": "application/json",
            "Accept-Encoding": "identity",
            "Content-Type": "application/json",
        }
        if permit.target.credential_ref is not None:
            if (
                not credential
                or len(credential) > 8192
                or re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", credential) is None
            ):
                raise ServiceFenceError("source_fence_credential_unavailable")
            headers["Authorization"] = "Bearer " + credential
        current = await self._authority.require_journal_snapshot(subject, diagnostic)
        ReadOnlyJournalGateway._permit(subject, diagnostic, current)
        if (current.connector, current.environment, current.target) != (
            permit.connector,
            permit.environment,
            permit.target,
        ):
            raise ServiceFenceError("source_fence_target_changed")
        try:
            async with asyncio.timeout(min(10, permit.target.request_timeout_seconds)):
                async with httpx.AsyncClient(
                    follow_redirects=False,
                    trust_env=False,
                    timeout=min(10, permit.target.request_timeout_seconds),
                ) as client:
                    async with client.stream(
                        "PUT",
                        permit.target.origin + "/v1/acceptance/seal-admission",
                        headers=headers,
                        content=assembly_bytes(request.input.model_dump(mode="json")),
                    ) as response:
                        if response.status_code != 200:
                            raise ServiceFenceError("source_fence_not_established")
                        if (
                            response.headers.get("Content-Type") != "application/json"
                            or response.headers.get("Content-Encoding", "identity") != "identity"
                        ):
                            raise ServiceFenceError("source_fence_encoding")
                        lengths = response.headers.get_list("Content-Length")
                        if (
                            len(lengths) != 1
                            or not lengths[0].isascii()
                            or not lengths[0].isdigit()
                            or not 1 <= int(lengths[0]) <= 16384
                        ):
                            raise ServiceFenceError("source_fence_byte_limit")
                        data = bytearray()
                        async for part in response.aiter_raw():
                            data.extend(part)
                            if len(data) > 16384:
                                raise ServiceFenceError("source_fence_byte_limit")
                        if len(data) != int(lengths[0]):
                            raise ServiceFenceError("source_fence_byte_limit")
                        raw = bytes(data)
            seal = ServiceAdmissionSeal.model_validate(
                decode_json(raw, max_bytes=16384, max_depth=16, max_nodes=1024)
            )
        except ServiceFenceError:
            raise
        except (httpx.HTTPError, ValueError, TypeError, TimeoutError):
            raise ServiceFenceError("source_fence_transport_or_protocol") from None
        if (
            seal.request != request.input
            or seal.scope.model_dump(mode="json") != permit.target.scope.to_payload()
        ):
            raise ServiceFenceError("source_fence_scope_mismatch")
        final = await self._authority.require_journal_snapshot(subject, diagnostic)
        ReadOnlyJournalGateway._permit(subject, diagnostic, final)
        if (final.connector, final.environment, final.target) != (
            permit.connector,
            permit.environment,
            permit.target,
        ):
            raise ServiceFenceError("source_fence_target_changed")
        return ServiceSealObservation(
            seal, raw, datetime.now(UTC), source_fence_verifier_checksum()
        )
