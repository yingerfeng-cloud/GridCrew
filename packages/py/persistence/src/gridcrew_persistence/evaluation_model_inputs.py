"""Verify historical input bytes without live send permission or a replacement tokenizer."""

import base64
import hashlib
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID, uuid5

from gridcrew_application import AuthorizationSubject, InvalidMutation
from gridcrew_application.artifacts import EvidenceRecord
from gridcrew_application.evaluation_input_rechecks import (
    HistoricalChatCounters,
    observe_input_boundary,
)
from gridcrew_contracts.evaluation import CaseId
from gridcrew_contracts.evaluation_models import HistoricalModelInput
from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.model_observations import ModelSendSnapshot
from gridcrew_contracts.model_sending import ModelInputEnvelopeDocument, ModelInputTokenCount
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from gridcrew_domain.assembly import payload_checksum

from gridcrew_persistence.model_call_models import ModelCallSendBinding
from gridcrew_persistence.model_input_evidence import KIND, NAMESPACE, SOURCE
from gridcrew_persistence.model_observation_documents import (
    ModelSourceBlobs,
    evidence_stamp,
    read_model_bytes,
)

HistoricalInputEncoder = Callable[
    [ModelCallRequest, ModelTargetDescriptor, bytes, ModelInputTokenCount], bytes
]


class HistoricalEvidenceReader(Protocol):
    async def get_evidence(
        self, subject: AuthorizationSubject, evidence_id: UUID
    ) -> EvidenceRecord: ...


async def historical_input(
    artifacts: HistoricalEvidenceReader,
    subject: AuthorizationSubject,
    blobs: ModelSourceBlobs,
    encoder: HistoricalInputEncoder,
    request: ModelCallRequest,
    send: ModelSendSnapshot,
    binding: ModelCallSendBinding,
    environment: str,
    *,
    counters: HistoricalChatCounters | None = None,
    boundary_case_id: CaseId | None = None,
) -> HistoricalModelInput | None:
    fields = (
        binding.input_evidence_id,
        binding.input_evidence_checksum,
        binding.input_payload_checksum,
    )
    if all(value is None for value in fields):
        # Old send bindings did not contain the immutable input capture. Keep unknown.
        return None
    if any(value is None for value in fields):
        raise InvalidMutation("Historical model input binding is incomplete")
    assert binding.input_evidence_id is not None
    evidence = await artifacts.get_evidence(subject, binding.input_evidence_id)
    stamp = evidence_stamp(evidence)
    doc = ModelInputEnvelopeDocument.model_validate(evidence.verification_details)
    expected_id = uuid5(NAMESPACE, f"{send.tenant_id}/{send.call_id}/{send.attempt}/{send.fence}")
    c, count = request.context, doc.token_count
    if (
        (evidence.tenant_id, evidence.organization_id, evidence.workspace_id)
        != (c.scope.tenant_id, c.scope.organization_id, c.scope.workspace_id)
        or (evidence.id, evidence.request_id) != (expected_id, str(expected_id))
        or evidence.source_kind != KIND
        or evidence.source != SOURCE
        or evidence.verification_status != "verified"
        or evidence.schema_version != 1
        or evidence.checksum != binding.input_evidence_checksum
        or evidence.checksum != payload_checksum(doc.model_dump(mode="json"))
        or evidence.service_or_model_version != send.target.model
        or evidence.data_time != doc.captured_at
        or (doc.tenant_id, doc.call_id, doc.attempt, doc.fence, doc.request_hash)
        != (send.tenant_id, send.call_id, send.attempt, send.fence, request.request_hash)
        or count.target != send.target
        or count.request_hash != request.request_hash
        or count.input_token_upper_bound > request.max_input_tokens
        or not doc.captured_at <= send.sent_at < request.deadline
        or doc.captured_at > datetime.now(UTC)
        or doc.payload_checksum != binding.input_payload_checksum
        or doc.object_key
        != (
            f"{environment}/tenants/{send.tenant_id}/model-inputs/"
            f"{send.call_id}/{send.attempt}/{send.fence}/{doc.body_checksum}.bin"
        )
    ):
        raise InvalidMutation("Historical input differs from the exact original send")
    raw = await read_model_bytes(
        blobs, doc.object_key, doc.body_checksum, doc.body_bytes, kind="input"
    )
    bundle = decode_json(raw, max_bytes=262144)
    if not isinstance(bundle, dict) or set(bundle) != {"messages_b64", "payload_b64"}:
        raise InvalidMutation("Historical model input envelope is invalid")
    m, p = bundle["messages_b64"], bundle["payload_b64"]
    if not isinstance(m, str) or not isinstance(p, str):
        raise InvalidMutation("Historical model input envelope is invalid")
    messages, payload = base64.b64decode(m, validate=True), base64.b64decode(p, validate=True)
    if (
        len(messages) > 65536
        or len(payload) > 131072
        or hashlib.sha256(messages).hexdigest() != count.messages_checksum
        or hashlib.sha256(payload).hexdigest() != doc.payload_checksum
        or encoder(request, send.target, messages, count) != payload
    ):
        raise InvalidMutation("Historical model input bytes differ from their exact encoding")
    current = await artifacts.get_evidence(subject, evidence.id)
    if evidence_stamp(current) != stamp:
        raise InvalidMutation("Historical model input Evidence changed during reads")
    recount = counters.recount(request, messages, count) if counters is not None else None
    boundary = (
        observe_input_boundary(request, messages, boundary_case_id)
        if boundary_case_id is not None
        else None
    )
    # Counting may access local deployment assets. Recheck Evidence/IAM after it,
    # without reacquiring execution/export permission for this historical read.
    if (recount is not None or boundary is not None) and (
        evidence_stamp(await artifacts.get_evidence(subject, evidence.id)) != stamp
    ):
        raise InvalidMutation("Historical model input Evidence changed during rechecks")
    return HistoricalModelInput(
        evidence_id=evidence.id,
        evidence_checksum=evidence.checksum,
        body_checksum=doc.body_checksum,
        payload_checksum=doc.payload_checksum,
        messages_checksum=count.messages_checksum,
        captured_at=doc.captured_at,
        recorded_input_token_bound=count.input_token_upper_bound,
        tokenizer_profile=count.tokenizer_profile,
        tokenizer_profile_checksum=count.tokenizer_profile_checksum,
        count_verification="recorded_not_recounted"
        if recount is None
        else "recounted_matches_original"
        if recount.verification == "matches_original"
        else "recounted_differs_original",
        token_recount=recount,
        boundary=boundary,
    )
