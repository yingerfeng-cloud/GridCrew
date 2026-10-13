"""Bounded source diagnostics through the existing Tool Gateway and server authority."""

import os
from collections.abc import Awaitable, Callable
from typing import cast
from uuid import UUID

from fastapi import Depends, FastAPI, Query, Request, Response
from gridcrew_application import AuthorizationSubject, PlatformApplicationError
from gridcrew_application.source_registrations import SourceRegistrationService
from gridcrew_contracts.document_connector import ConnectorDiagnosticReadRequest, DocumentReadOutput
from gridcrew_contracts.source_reads import SourceReadList, SourceReadView
from gridcrew_contracts.source_registrations import RegisterSourceRequest, SourceRegistrationView
from gridcrew_tool_gateway.document_connector import (
    ConnectorReadError,
    ConnectorReadPermit,
)

from gridcrew_api.document_sources import DocumentSourceService
from gridcrew_api.registry_routes import ERRORS


class DocumentSourceUnavailable(PlatformApplicationError):
    code = "GC-DOCUMENT-SOURCE-UNAVAILABLE"
    status_code = 503


READ_ERRORS = frozenset(
    {
        "authorization_witness_mismatch",
        "credential_unavailable",
        "connector_http_failure",
        "unsupported_response_encoding",
        "unsupported_response_type",
        "response_byte_limit",
        "connector_timeout",
        "connector_transport_failure",
        "connector_output_contract",
        "connector_content_encoding",
        "connector_receipt_mismatch",
    }
)


class SourceCredentialResolver:
    async def resolve(self, permit: ConnectorReadPermit) -> str | None:
        if permit.target.credential_ref != "env:GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN":
            return None
        return os.environ.get("GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN")


def register_document_source_routes(
    app: FastAPI, subject_dependency: Callable[..., Awaitable[AuthorizationSubject]]
) -> None:
    marker = Depends(subject_dependency)

    @app.post(
        "/api/v1/connector-document-reads",
        response_model=DocumentReadOutput,
        responses={
            **ERRORS,
            200: {
                "headers": {
                    "X-GridCrew-Source-Read-ID": {
                        "description": "Immutable server diagnostic observation ID",
                        "schema": {"type": "string", "format": "uuid"},
                    }
                }
            },
        },
        tags=["connector-source-diagnostics"],
        operation_id="read_connector_document_source",
    )
    async def read_document(
        request: Request,
        payload: ConnectorDiagnosticReadRequest,
        response: Response,
        subject: AuthorizationSubject = marker,
    ) -> DocumentReadOutput:
        service = cast(DocumentSourceService, request.app.state.runtime.document_sources)
        try:
            output, record = await service.read(subject, payload)
            response.headers["X-GridCrew-Source-Read-ID"] = str(record.id)
            return output
        except ConnectorReadError as error:
            code = str(error) if str(error) in READ_ERRORS else "connector_read_failure"
            raise DocumentSourceUnavailable(f"受控资料读取未完成 ({code})") from None

    @app.get(
        "/api/v1/connector-document-reads",
        response_model=SourceReadList,
        responses=ERRORS,
        tags=["connector-source-diagnostics"],
        operation_id="list_connector_document_reads",
    )
    async def recent_reads(
        request: Request,
        environment_id: UUID,
        limit: int = Query(default=20, ge=1, le=50),
        subject: AuthorizationSubject = marker,
    ) -> SourceReadList:
        service = cast(DocumentSourceService, request.app.state.runtime.document_sources)
        return await service.recent(subject, environment_id, limit)

    @app.get(
        "/api/v1/connector-document-reads/{read_id}",
        response_model=SourceReadView,
        responses=ERRORS,
        tags=["connector-source-diagnostics"],
        operation_id="get_connector_document_read",
    )
    async def get_read(
        request: Request, read_id: UUID, subject: AuthorizationSubject = marker
    ) -> SourceReadView:
        service = cast(DocumentSourceService, request.app.state.runtime.document_sources)
        return await service.get(subject, read_id)

    @app.post(
        "/api/v1/connector-source-registrations",
        response_model=SourceRegistrationView,
        responses=ERRORS,
        tags=["connector-source-diagnostics"],
        operation_id="register_connector_source_provenance",
    )
    async def associate_source(
        request: Request, payload: RegisterSourceRequest, subject: AuthorizationSubject = marker
    ) -> SourceRegistrationView:
        service = cast(SourceRegistrationService, request.app.state.runtime.source_registrations)
        return await service.register(subject, payload)

    @app.get(
        "/api/v1/connector-source-registrations/{registration_id}",
        response_model=SourceRegistrationView,
        responses=ERRORS,
        tags=["connector-source-diagnostics"],
        operation_id="get_connector_source_provenance",
    )
    async def get_registration(
        request: Request, registration_id: UUID, subject: AuthorizationSubject = marker
    ) -> SourceRegistrationView:
        service = cast(SourceRegistrationService, request.app.state.runtime.source_registrations)
        return await service.get(subject, registration_id)
