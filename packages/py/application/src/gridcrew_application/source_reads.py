"""Immutable source observation port and byte verification, without execution authority."""

import base64
import binascii
import hashlib
from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID, uuid4

from gridcrew_contracts.document_connector import ConnectorDiagnosticReadRequest, DocumentReadOutput
from gridcrew_contracts.source_reads import SourceReadView
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application.authorization import ActorContext
from gridcrew_application.platform import InvalidMutation


class SourceReadStore(Protocol):
    async def find_operation(
        self, tenant: UUID, actor: UUID, key: str
    ) -> SourceReadView | None: ...

    async def get(self, tenant: UUID, actor: UUID, identity: UUID) -> SourceReadView | None: ...

    async def recent(
        self, tenant: UUID, actor: UUID, environment: UUID, limit: int
    ) -> tuple[SourceReadView, ...]: ...

    async def save(self, context: ActorContext, record: SourceReadView) -> SourceReadView: ...


def observe_source_read(
    context: ActorContext, request: ConnectorDiagnosticReadRequest, output: DocumentReadOutput
) -> SourceReadView:
    """Called only on the server after current Gateway authorization and transport validation."""
    if (
        context.tenant_id != request.environment.scope.tenant_id
        or context.tenant_id != request.connector.scope.tenant_id
        or output.request_key != request.operation_key
        or output.document_key != request.input.document_key
        or output.document_version != request.input.document_version
        or output.checksum != request.input.expected_checksum
    ):
        raise InvalidMutation("Source observation identity does not match its request")
    try:
        content = base64.b64decode(output.content_base64, validate=True)
    except (ValueError, binascii.Error):
        raise InvalidMutation("Source observation bytes are invalid") from None
    if len(content) != output.size_bytes or hashlib.sha256(content).hexdigest() != output.checksum:
        raise InvalidMutation("Source observation checksum does not match its bytes")
    return SourceReadView(
        id=uuid4(),
        tenant_id=context.tenant_id,
        actor_id=context.principal_id,
        operation_key=request.operation_key,
        connector=request.connector,
        environment=request.environment,
        input=request.input,
        request_checksum=payload_checksum(request.model_dump(mode="json")),
        response_checksum=payload_checksum(output.model_dump(mode="json")),
        receipt_id=output.receipt_id,
        service_version=output.service_version,
        media_type=output.media_type,
        size_bytes=output.size_bytes,
        data_time=output.data_time,
        observed_at=datetime.now(UTC),
    )
