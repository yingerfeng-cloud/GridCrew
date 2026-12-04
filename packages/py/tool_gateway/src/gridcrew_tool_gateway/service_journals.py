"""Privileged bounded journal diagnostics over the existing synthetic connector.

No Agent Tool contract, task execution permit, hidden retry or evaluation score.
"""

import asyncio
import base64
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
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.service_journals import JournalDiagnosticRequest, ServiceJournalPage
from gridcrew_domain.assembly import payload_checksum

from gridcrew_tool_gateway.document_connector import (
    ConnectorCredentialResolver,
    ConnectorReadPermit,
    document_connector_binding,
)


class JournalReadError(ValueError):
    """Finite diagnostics only; never an origin, credential or source response body."""


class JournalReadAuthority(Protocol):
    async def require_journal_snapshot(
        self, subject: AuthorizationSubject, request: JournalDiagnosticRequest
    ) -> ConnectorReadPermit: ...


def journal_request_digest(request: JournalDiagnosticRequest) -> str:
    return payload_checksum(
        {
            "authorization_profile": "gridcrew.whole-source-journal.authorization.v1",
            "request": request.model_dump(mode="json"),
        }
    )


def journal_verifier_checksum() -> str:
    return payload_checksum(
        {
            f"{package}/{name}": hashlib.sha256(
                files(package).joinpath(name).read_bytes()
            ).hexdigest()
            for package, names in (
                (
                    "gridcrew_tool_gateway",
                    (
                        "service_journals.py",
                        "document_connector.py",
                        "registry_diagnostic_authority.py",
                    ),
                ),
                ("gridcrew_contracts", ("service_journals.py", "json_values.py")),
                ("gridcrew_application", ("connector_targets.py",)),
            )
            for name in names
        }
    )


@dataclass(frozen=True, slots=True)
class JournalHttpObservation:
    page: ServiceJournalPage = field(repr=False)
    raw_response: bytes = field(repr=False)
    observed_at: datetime
    verifier_checksum: str


@dataclass(frozen=True, slots=True)
class JournalWindowObservation:
    pages: tuple[JournalHttpObservation, ...] = field(repr=False)
    window_checksum: str


class ReadOnlyJournalGateway:
    def __init__(
        self,
        authority: JournalReadAuthority,
        credentials: ConnectorCredentialResolver | None = None,
    ) -> None:
        self._authority, self._credentials = authority, credentials

    @staticmethod
    def _permit(
        subject: AuthorizationSubject,
        request: JournalDiagnosticRequest,
        permit: ConnectorReadPermit,
    ) -> None:
        c, d = permit.context, permit.connector
        expected = document_connector_binding()
        if (
            (c.tenant_id, c.principal_id, c.actor_type, c.authentication_method)
            != (
                subject.tenant_id,
                subject.principal_id,
                subject.actor_type,
                subject.authentication_method,
            )
            or d.reference != asset_reference_from_contract(request.connector)
            or permit.environment != asset_reference_from_contract(request.environment)
            or permit.request_digest != journal_request_digest(request)
            or permit.target.scope.tenant_id != subject.tenant_id
            or not scope_allows(permit.environment.scope, permit.target.scope)
            or not scope_allows(permit.environment.scope, d.reference.scope)
            or (
                d.binding_id,
                d.implementation_digest,
                d.input_schema_checksum,
                d.output_schema_checksum,
            )
            != (
                expected.binding_id,
                expected.implementation_digest,
                expected.input_schema_checksum,
                expected.output_schema_checksum,
            )
        ):
            raise JournalReadError("journal_authorization_witness_mismatch")

    async def read_page(
        self, subject: AuthorizationSubject, request: JournalDiagnosticRequest
    ) -> JournalHttpObservation:
        permit = await self._authority.require_journal_snapshot(subject, request)
        self._permit(subject, request, permit)
        credential = (
            await self._credentials.resolve(permit)
            if permit.target.credential_ref is not None and self._credentials is not None
            else None
        )
        headers = {
            "Accept": "application/json",
            "Accept-Encoding": "identity",
            "X-GridCrew-Journal-Request": base64.b64encode(
                assembly_bytes(request.input.model_dump(mode="json"))
            ).decode(),
        }
        if permit.target.credential_ref is not None:
            if (
                not credential
                or len(credential) > 8192
                or re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", credential) is None
            ):
                raise JournalReadError("journal_credential_unavailable")
            headers["Authorization"] = "Bearer " + credential
        current = await self._authority.require_journal_snapshot(subject, request)
        self._permit(subject, request, current)
        if (current.connector, current.environment, current.target) != (
            permit.connector,
            permit.environment,
            permit.target,
        ):
            raise JournalReadError("journal_source_changed")
        try:
            async with asyncio.timeout(min(permit.target.request_timeout_seconds, 10)):
                async with httpx.AsyncClient(
                    follow_redirects=False,
                    trust_env=False,
                    timeout=min(permit.target.request_timeout_seconds, 10),
                ) as client:
                    async with client.stream(
                        "GET",
                        permit.target.origin + "/v1/acceptance/journal-snapshot",
                        headers=headers,
                    ) as response:
                        if response.status_code != 200:
                            raise JournalReadError("journal_http_failure")
                        if (
                            response.headers.get("Content-Type") != "application/json"
                            or response.headers.get("Content-Encoding", "identity") != "identity"
                        ):
                            raise JournalReadError("journal_response_encoding")
                        lengths = response.headers.get_list("Content-Length")
                        if (
                            len(lengths) != 1
                            or not lengths[0].isascii()
                            or not lengths[0].isdigit()
                            or not 1 <= int(lengths[0]) <= 1048576
                        ):
                            raise JournalReadError("journal_response_byte_limit")
                        data = bytearray()
                        async for part in response.aiter_raw():
                            data.extend(part)
                            if len(data) > 1048576:
                                raise JournalReadError("journal_response_byte_limit")
                        if len(data) != int(lengths[0]):
                            raise JournalReadError("journal_response_byte_limit")
                        raw = bytes(data)
            page = ServiceJournalPage.model_validate(
                decode_json(raw, max_bytes=1048576, max_depth=24, max_nodes=32768)
            )
        except JournalReadError:
            raise
        except (httpx.HTTPError, TimeoutError, ValueError):
            raise JournalReadError("journal_source_unavailable") from None
        if (
            page.request != request.input
            or page.scope.model_dump(mode="json") != permit.target.scope.to_payload()
        ):
            raise JournalReadError("journal_snapshot_source_mismatch")
        after = await self._authority.require_journal_snapshot(subject, request)
        self._permit(subject, request, after)
        if (after.connector, after.environment, after.target) != (
            permit.connector,
            permit.environment,
            permit.target,
        ):
            raise JournalReadError("journal_source_changed")
        return JournalHttpObservation(page, raw, datetime.now(UTC), journal_verifier_checksum())

    async def read_window(
        self, subject: AuthorizationSubject, request: JournalDiagnosticRequest
    ) -> JournalWindowObservation:
        try:
            return await self._read_window(subject, request)
        except TimeoutError:
            raise JournalReadError("journal_window_timeout") from None

    async def _read_window(
        self, subject: AuthorizationSubject, request: JournalDiagnosticRequest
    ) -> JournalWindowObservation:
        pages: list[JournalHttpObservation] = []
        current = request
        size = 0
        async with asyncio.timeout(120):
            for number in range(32):
                value = await self.read_page(subject, current)
                page = value.page
                size += len(value.raw_response)
                if (
                    size > 8388608
                    or page.document_end_sequence - request.input.after_document_sequence > 4096
                    or page.publication_end_sequence - request.input.after_publication_sequence
                    > 4096
                ):
                    raise JournalReadError("journal_window_byte_or_row_bound")
                if pages and (
                    page.instance_id,
                    page.scope,
                    page.document_end_sequence,
                    page.publication_end_sequence,
                    value.verifier_checksum,
                ) != (
                    pages[0].page.instance_id,
                    pages[0].page.scope,
                    pages[0].page.document_end_sequence,
                    pages[0].page.publication_end_sequence,
                    pages[0].verifier_checksum,
                ):
                    raise JournalReadError("journal_window_source_changed")
                pages.append(value)
                if page.complete:
                    return JournalWindowObservation(
                        tuple(pages),
                        payload_checksum(
                            {
                                "request": request.model_dump(mode="json"),
                                "pages": [
                                    hashlib.sha256(p.raw_response).hexdigest() for p in pages
                                ],
                                "verifier_checksum": value.verifier_checksum,
                            }
                        ),
                    )
                key = request.input.request_key + f".p{number + 1}"
                if len(key) > 256:
                    raise JournalReadError("journal_window_request_key_bound")
                next_input = request.input.model_copy(
                    update={
                        "request_key": key,
                        "after_document_sequence": page.next_document_sequence,
                        "after_publication_sequence": page.next_publication_sequence,
                        "through_document_sequence": page.document_end_sequence,
                        "through_publication_sequence": page.publication_end_sequence,
                        "expected_instance_id": page.instance_id,
                    }
                )
                current = request.model_copy(update={"input": next_input})
        raise JournalReadError("journal_window_page_bound")
