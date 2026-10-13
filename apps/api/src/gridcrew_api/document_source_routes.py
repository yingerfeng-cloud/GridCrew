"""Bounded source diagnostics through the existing Tool Gateway and server authority."""

import os
from collections.abc import Awaitable, Callable
from typing import cast

from fastapi import Depends, FastAPI, Request
from gridcrew_application import AuthorizationSubject, PlatformApplicationError
from gridcrew_contracts.document_connector import ConnectorDiagnosticReadRequest, DocumentReadOutput
from gridcrew_tool_gateway.document_connector import (
    ConnectorReadError,
    ConnectorReadPermit,
    ReadOnlyDocumentGateway,
)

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
        responses=ERRORS,
        tags=["connector-source-diagnostics"],
        operation_id="read_connector_document_source",
    )
    async def read_document(
        request: Request,
        payload: ConnectorDiagnosticReadRequest,
        subject: AuthorizationSubject = marker,
    ) -> DocumentReadOutput:
        gateway = cast(ReadOnlyDocumentGateway, request.app.state.runtime.document_source_gateway)
        try:
            return await gateway.read_document(subject, payload)
        except ConnectorReadError as error:
            code = str(error) if str(error) in READ_ERRORS else "connector_read_failure"
            raise DocumentSourceUnavailable(f"受控资料读取未完成 ({code})") from None
