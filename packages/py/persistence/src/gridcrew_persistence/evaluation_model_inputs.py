"""Verify historical input bytes without live send permission or a replacement tokenizer."""

import base64
import hashlib
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Literal, Protocol
from uuid import UUID, uuid5

from gridcrew_application import AuthorizationSubject, InvalidMutation
from gridcrew_application.artifacts import EvidenceRecord
from gridcrew_application.evaluation_cohorts import (
    V58_COUNTED_INPUT_VERIFIER,
    V58_ESTIMATE_VERIFIER,
    V58_ESTIMATOR,
)
from gridcrew_application.evaluation_input_rechecks import (
    HistoricalChatCounters,
    input_recheck_verifier_checksum,
    observe_input_boundary,
)
from gridcrew_application.model_input_exports import ApprovedModelPayload, approved_model_payloads
from gridcrew_application.model_messages import ModelMessageInputEstimator
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.evaluation import CaseId
from gridcrew_contracts.evaluation_models import HistoricalEstimatedModelInput, HistoricalModelInput
from gridcrew_contracts.evaluation_requests import CASE_INPUT_PROFILE_V2
from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.model_input_estimates import (
    EstimatedModelInputEnvelopeDocument,
    ModelInputTokenEstimate,
)
from gridcrew_contracts.model_observations import ModelSendSnapshot
from gridcrew_contracts.model_sending import ModelInputEnvelopeDocument, ModelInputTokenCount
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from gridcrew_domain.assembly import payload_checksum

from gridcrew_persistence.model_call_models import ModelCallSendBinding
from gridcrew_persistence.model_input_evidence import (
    ESTIMATED_KIND,
    ESTIMATED_SOURCE,
    KIND,
    NAMESPACE,
    SOURCE,
    EstimatedEncoder,
)
from gridcrew_persistence.model_observation_documents import (
    ModelSourceBlobs,
    evidence_stamp,
    read_model_bytes,
)

HistoricalInputEncoder = Callable[
    [ModelCallRequest, ModelTargetDescriptor, bytes, ModelInputTokenCount], bytes
]
HistoricalCaseInputResolver = Callable[[PayloadReference], Awaitable[ApprovedModelPayload | None]]
HistoricalRequestViewResolver = Callable[[], Awaitable[Literal[1, 2, 3, 4, 5]]]


def _v2_case_reference(request: ModelCallRequest, messages: bytes) -> PayloadReference | None:
    """Inspect retained request bytes; a profile never grants approval by itself."""
    try:
        frames = decode_json(messages, max_bytes=65536)
        if not isinstance(frames, list) or len(frames) not in {2, 3}:
            return None
        user_frame = frames[1]
        if not isinstance(user_frame, dict):
            return None
        content = user_frame.get("content")
        if not isinstance(content, str):
            return None
        user = decode_json(content, max_bytes=65536)
        if not isinstance(user, dict):
            return None
        request_text = user.get("task_request")
        if isinstance(request_text, dict):
            legacy_checksums = {payload.checksum for payload in approved_model_payloads()}
            candidates = [
                reference
                for reference in request.input_references
                if reference.checksum not in legacy_checksums
            ]
            if len(candidates) != 1:
                raise InvalidMutation(
                    "Historical v2 request has no unique original Artifact reference"
                )
            return candidates[0]
        if not isinstance(request_text, str):
            return None
        raw = request_text.encode("utf-8")
        document = decode_json(raw, max_bytes=65536)
        if not isinstance(document, dict) or document.get("profile") not in {
            CASE_INPUT_PROFILE_V2,
            "gridcrew.m3.synthetic.case-input.v3",
        }:
            return None
    except ValueError:
        # Existing boundary checks retain malformed legacy captures as violations.
        return None
    checksum = hashlib.sha256(raw).hexdigest()
    references = [
        reference for reference in request.input_references if reference.checksum == checksum
    ]
    if len(references) != 1:
        raise InvalidMutation("Historical v2 request has no unique original Artifact reference")
    return references[0]


class HistoricalEvidenceReader(Protocol):
    def get_evidence(
        self, subject: AuthorizationSubject, evidence_id: UUID
    ) -> Awaitable[EvidenceRecord]: ...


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
    estimated_inputs_enabled: bool = False,
    estimated_encoder: EstimatedEncoder | None = None,
    input_estimator: ModelMessageInputEstimator | None = None,
    case_input_resolver: HistoricalCaseInputResolver | None = None,
    request_view_resolver: HistoricalRequestViewResolver | None = None,
    original_v58: bool = False,
) -> HistoricalModelInput | HistoricalEstimatedModelInput | None:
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
    doc: ModelInputEnvelopeDocument | EstimatedModelInputEnvelopeDocument
    if evidence.source_kind == ESTIMATED_KIND:
        if estimated_inputs_enabled is not True:
            raise InvalidMutation("Historical estimated input reading is disabled")
        doc = EstimatedModelInputEnvelopeDocument.model_validate(evidence.verification_details)
    else:
        doc = ModelInputEnvelopeDocument.model_validate(evidence.verification_details)
    expected_id = uuid5(NAMESPACE, f"{send.tenant_id}/{send.call_id}/{send.attempt}/{send.fence}")
    c = request.context
    measurement = (
        doc.input_estimate
        if isinstance(doc, EstimatedModelInputEnvelopeDocument)
        else doc.token_count
    )
    bound = (
        measurement.estimated_input_tokens
        if isinstance(measurement, ModelInputTokenEstimate)
        else measurement.input_token_upper_bound
    )
    kind, source, version = (
        (ESTIMATED_KIND, ESTIMATED_SOURCE, 2)
        if isinstance(doc, EstimatedModelInputEnvelopeDocument)
        else (KIND, SOURCE, 1)
    )
    if (
        (evidence.tenant_id, evidence.organization_id, evidence.workspace_id)
        != (c.scope.tenant_id, c.scope.organization_id, c.scope.workspace_id)
        or (evidence.id, evidence.request_id) != (expected_id, str(expected_id))
        or evidence.source_kind != kind
        or evidence.source != source
        or evidence.verification_status != "verified"
        or evidence.schema_version != version
        or evidence.checksum != binding.input_evidence_checksum
        or evidence.checksum != payload_checksum(doc.model_dump(mode="json"))
        or evidence.service_or_model_version != send.target.model
        or evidence.data_time != doc.captured_at
        or (doc.tenant_id, doc.call_id, doc.attempt, doc.fence, doc.request_hash)
        != (send.tenant_id, send.call_id, send.attempt, send.fence, request.request_hash)
        or measurement.target != send.target
        or measurement.request_hash != request.request_hash
        or bound > request.max_input_tokens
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
        or hashlib.sha256(messages).hexdigest() != measurement.messages_checksum
        or hashlib.sha256(payload).hexdigest() != doc.payload_checksum
    ):
        raise InvalidMutation("Historical model input bytes differ from their exact encoding")
    verification = "recorded_not_recomputed"
    if isinstance(measurement, ModelInputTokenEstimate):
        if measurement.payload_checksum != doc.payload_checksum:
            raise InvalidMutation("Historical input estimate differs from its original payload")
        if estimated_encoder is not None and input_estimator is not None:
            try:
                recomputed = ModelInputTokenEstimate.model_validate(
                    input_estimator.estimate(request, send.target, messages).model_dump()
                )
                comparison = recomputed
                if original_v58 and measurement.estimator_checksum == V58_ESTIMATOR:
                    # The original codec is identical. Its fingerprint included the HTTP adapter,
                    # which now adds a correlation header. Re-encode the complete original body.
                    comparison = recomputed.model_copy(update={"estimator_checksum": V58_ESTIMATOR})
                if (comparison.profile, comparison.estimator_checksum) == (
                    measurement.profile,
                    measurement.estimator_checksum,
                ):
                    verification = (
                        "recomputed_matches_original"
                        if (
                            comparison == measurement
                            and estimated_encoder(request, send.target, messages, recomputed)
                            == payload
                        )
                        else "recomputed_differs_original"
                    )
            except Exception:
                raise InvalidMutation(
                    "Historical input estimation asset failed its exact recheck"
                ) from None
    elif encoder(request, send.target, messages, measurement) != payload:
        raise InvalidMutation("Historical model input bytes differ from their exact encoding")
    current = await artifacts.get_evidence(subject, evidence.id)
    if evidence_stamp(current) != stamp:
        raise InvalidMutation("Historical model input Evidence changed during reads")
    recount = (
        counters.recount(request, messages, measurement)
        if counters is not None and isinstance(measurement, ModelInputTokenCount)
        else None
    )
    approved_case_input = None
    request_reference = _v2_case_reference(request, messages)
    if request_reference is not None:
        if case_input_resolver is None:
            raise InvalidMutation("Historical v2 input has no independent Dataset binding reader")
        approved_case_input = await case_input_resolver(request_reference)
        if approved_case_input is None or approved_case_input.request_binding is None:
            raise InvalidMutation("Historical v2 input has no exact original Dataset binding")
    expected_request_view_version = (
        await request_view_resolver()
        if approved_case_input is not None
        and boundary_case_id is not None
        and request_view_resolver is not None
        else None
    )
    boundary = (
        observe_input_boundary(
            request,
            messages,
            boundary_case_id,
            estimated_contexts_enabled=isinstance(doc, EstimatedModelInputEnvelopeDocument),
            approved_case_input=approved_case_input,
            expected_request_view_version=expected_request_view_version,
        )
        if boundary_case_id is not None
        else None
    )
    if original_v58 and boundary is not None:
        boundary = boundary.model_copy(
            update={
                "verifier_checksum": V58_ESTIMATE_VERIFIER
                if isinstance(doc, EstimatedModelInputEnvelopeDocument)
                else V58_COUNTED_INPUT_VERIFIER,
            }
        )
    # Counting may access local deployment assets. Recheck Evidence/IAM after it,
    # without reacquiring execution/export permission for this historical read.
    if (
        recount is not None
        or boundary is not None
        or isinstance(measurement, ModelInputTokenEstimate)
    ) and (evidence_stamp(await artifacts.get_evidence(subject, evidence.id)) != stamp):
        raise InvalidMutation("Historical model input Evidence changed during rechecks")
    if request_reference is not None:
        assert case_input_resolver is not None
        if await case_input_resolver(request_reference) != approved_case_input:
            raise InvalidMutation(
                "Historical Dataset request binding changed during input rechecks"
            )
    common = dict(
        evidence_id=evidence.id,
        evidence_checksum=evidence.checksum,
        body_checksum=doc.body_checksum,
        payload_checksum=doc.payload_checksum,
        messages_checksum=measurement.messages_checksum,
        captured_at=doc.captured_at,
        boundary=boundary,
    )
    if isinstance(measurement, ModelInputTokenEstimate):
        return HistoricalEstimatedModelInput.model_validate(
            {
                **common,
                "estimated_input_tokens": measurement.estimated_input_tokens,
                "estimator_profile": measurement.profile,
                "estimator_checksum": measurement.estimator_checksum,
                "estimate_checksum": payload_checksum(measurement.model_dump(mode="json")),
                "estimate_verifier_checksum": V58_ESTIMATE_VERIFIER
                if original_v58
                else input_recheck_verifier_checksum(estimated_inputs=True),
                "estimate_verification": verification,
            }
        )
    return HistoricalModelInput.model_validate(
        {
            **common,
            "recorded_input_token_bound": measurement.input_token_upper_bound,
            "tokenizer_profile": measurement.tokenizer_profile,
            "tokenizer_profile_checksum": measurement.tokenizer_profile_checksum,
            "count_verification": "recorded_not_recounted"
            if recount is None
            else "recounted_matches_original"
            if recount.verification == "matches_original"
            else "recounted_differs_original",
            "token_recount": recount,
        }
    )
