"""Shared byte/identity checks. Callers must separately authorize every scoped read."""

import asyncio
import hashlib
import json
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Literal, Protocol
from uuid import NAMESPACE_URL, uuid5

from gridcrew_application import (
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSubject,
    InvalidMutation,
    ResourceAttributes,
    ResourceNotFound,
    ResourceScope,
)
from gridcrew_application.artifacts import EvidenceRecord, StoredObjectMetadata
from gridcrew_application.evaluation_privacy_operations import observe_evidence_read
from gridcrew_application.policy import Action
from gridcrew_contracts.gateways import ModelCallReceipt, ModelCallRequest
from gridcrew_contracts.model_observations import (
    ModelObservationDocument,
    ModelObservationDocumentV2,
    ModelSendSnapshot,
    TransportObservationDocument,
)
from gridcrew_domain.assembly import payload_checksum

from gridcrew_persistence.models import Evidence
from gridcrew_persistence.selected_permissions import require_current_action

SOURCE = "gridcrew.model-gateway.transport.v1"
KIND = "model_transport_observation_v1"
NAMESPACE = uuid5(NAMESPACE_URL, SOURCE)


class ModelSourceBlobs(Protocol):
    def head(self, key: str) -> StoredObjectMetadata: ...
    def get_bytes_bounded(self, key: str, max_bytes: int) -> bytes: ...


def evidence_stamp(evidence: EvidenceRecord) -> str:
    return hashlib.sha256(
        json.dumps(asdict(evidence), sort_keys=True, default=str).encode()
    ).hexdigest()


def receipt_checksum(receipt: ModelCallReceipt) -> str:
    return payload_checksum(receipt.model_copy(update={"evidence_ids": ()}).model_dump(mode="json"))


def request_id_checksum(value: str | None) -> str | None:
    try:
        return hashlib.sha256(value.encode()).hexdigest() if value is not None else None
    except UnicodeError:
        raise InvalidMutation("Invalid transport request identity") from None


def observation_document(row: Evidence | EvidenceRecord | None) -> TransportObservationDocument:
    if (
        row is None
        or row.source_kind != KIND
        or row.source != SOURCE
        or row.verification_status != "verified"
        or row.schema_version not in (1, 2)
    ):
        raise ResourceNotFound("Verified server transport observation is unavailable")
    try:
        if row.schema_version == 2:
            return ModelObservationDocumentV2.model_validate(row.verification_details)
        return ModelObservationDocument.model_validate(row.verification_details)
    except ValueError:
        raise InvalidMutation("Stored transport observation is invalid") from None


def verify_observation_document(
    row: Evidence | EvidenceRecord,
    doc: TransportObservationDocument,
    request: ModelCallRequest,
    send: ModelSendSnapshot,
    receipt: ModelCallReceipt,
    *,
    environment: str,
) -> None:
    c = request.context
    if (
        row.schema_version != (2 if isinstance(doc, ModelObservationDocumentV2) else 1)
        or row.tenant_id != c.scope.tenant_id
        or (row.organization_id, row.workspace_id)
        != (c.scope.organization_id, c.scope.workspace_id)
        or row.checksum != payload_checksum(doc.model_dump(mode="json"))
        or row.id != uuid5(NAMESPACE, row.checksum)
        or row.request_id != str(row.id)
        or row.service_or_model_version != send.target.model
        or row.data_time != doc.observed_at
        or doc.observed_at > datetime.now(UTC)
        or (doc.tenant_id, doc.call_id, doc.attempt, doc.request_hash)
        != (send.tenant_id, send.call_id, send.attempt, request.request_hash)
        or doc.send_checksum != payload_checksum(send.model_dump(mode="json"))
        or doc.object_key
        != (
            f"{environment}/tenants/{send.tenant_id}/model-observations/"
            f"{send.call_id}/{send.attempt}/{doc.body_checksum}.bin"
        )
        or doc.receipt_checksum != receipt_checksum(receipt)
        or doc.provider_request_id_checksum != request_id_checksum(receipt.provider_request_id)
    ):
        raise InvalidMutation("Transport evidence and receipt identities differ")


async def read_observation_bytes(
    blobs: ModelSourceBlobs,
    authorization: AuthorizationService,
    subject: AuthorizationSubject,
    evidence: Evidence | EvidenceRecord,
) -> bytes:
    """Read an existing response under the current principal's exact Evidence permission."""
    async with observe_evidence_read(
        require_current_action(
            authorization,
            subject,
            AuthorizationRequest(
                Action.EVIDENCE_READ.value,
                "evidence",
                evidence.id,
                ResourceScope(evidence.tenant_id, evidence.organization_id, evidence.workspace_id),
            ),
            ResourceAttributes(status="active"),
        )
    ):
        doc = observation_document(evidence)
        return await read_model_bytes(blobs, doc.object_key, doc.body_checksum, doc.body_bytes)


async def read_model_bytes(
    blobs: ModelSourceBlobs,
    key: str,
    checksum: str,
    size: int,
    *,
    kind: Literal["input", "response", "authorization"] = "response",
) -> bytes:
    info = await asyncio.to_thread(blobs.head, key)
    if (
        not 0 <= size <= 262144
        or info.size_bytes != size
        or info.checksum != checksum
        or info.media_type != "application/octet-stream"
    ):
        raise InvalidMutation(f"Stored model {kind} metadata differs")
    body = await asyncio.to_thread(blobs.get_bytes_bounded, key, 262144)
    if len(body) != size or hashlib.sha256(body).hexdigest() != checksum:
        raise InvalidMutation(f"Stored model {kind} bytes differ")
    return body
