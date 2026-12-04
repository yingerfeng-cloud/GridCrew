"""Normalize transport facts only. Candidate text still lacks Agent semantic validation."""

import hashlib
import json
from importlib.resources import files

from gridcrew_contracts.agent_evidence import ModelCandidateUnavailable
from gridcrew_contracts.gateways import CallCost, GatewayError, ModelCallReceipt, TokenUsage
from gridcrew_contracts.model_observations import ModelWireContext

from gridcrew_model_gateway.chat_reply import decode_chat_reply


class ModelCandidateDecoder:
    @property
    def checksum(self) -> str:
        package = files("gridcrew_model_gateway")
        sources = {
            name: hashlib.sha256(package.joinpath(name).read_bytes()).hexdigest()
            for name in ("transport_receipt.py", "chat_reply.py")
        }
        return hashlib.sha256(
            json.dumps(sources, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()

    def extract(self, context: ModelWireContext, body: bytes) -> bytes:
        return extract_model_candidate(context, body)


def extract_model_candidate(context: ModelWireContext, body: bytes) -> bytes:
    """Extract only from a complete exact-model protocol reply, never accept caller text."""
    receipt = normalize_transport_receipt(context, body)
    if (
        receipt.error is None
        or receipt.error.reason_code != "model.semantic_validation_required"
        or context.http_status != 200
        or context.received_at is None
        or context.received_at >= context.request.deadline
        or receipt.cancelled_late
    ):
        raise ModelCandidateUnavailable("agent.model_candidate_unavailable")
    observed = decode_chat_reply(
        context.send.target.provider_profile,
        context.http_status,
        body,
        provider_request_id=context.provider_request_id,
    )
    if observed.disposition != "candidate" or observed.content is None:
        raise ModelCandidateUnavailable("agent.model_candidate_unavailable")
    if (
        observed.usage.input_tokens is not None
        and observed.usage.input_tokens > context.request.max_input_tokens
    ) or (
        observed.usage.output_tokens is not None
        and observed.usage.output_tokens > context.request.max_output_tokens
    ):
        raise ModelCandidateUnavailable("agent.model_token_limit")
    return observed.content


def normalize_transport_receipt(context: ModelWireContext, body: bytes) -> ModelCallReceipt:
    if not isinstance(body, bytes) or len(body) > 262144:
        raise ValueError("bounded_original_response_bytes_required")
    request, send = context.request, context.send
    if context.http_status is None:
        if body:
            raise ValueError("unknown_transport_cannot_claim_response_bytes")
        return ModelCallReceipt(
            call_key=request.call_key,
            request_hash=request.request_hash,
            attempt=send.attempt,
            outcome="unknown",
            provider_key=send.target.provider_profile,
            requested_target=send.target.target_key,
            sent_at=send.sent_at,
            usage=TokenUsage(),
            cost=CallCost(status="unknown"),
            error=GatewayError(
                category="outcome_unknown", reason_code=f"model.{context.transport_error}"
            ),
        )
    observed = decode_chat_reply(
        send.target.provider_profile,
        context.http_status,
        body,
        provider_request_id=context.provider_request_id,
    )
    # Receiving valid protocol text does not prove a valid or safe Agent decision.
    reason = (
        "model.semantic_validation_required"
        if observed.disposition == "candidate"
        else observed.reason_code
    )
    category = "validation"
    if observed.disposition == "http_error":
        category = (
            "transient_dependency"
            if context.http_status in {408, 429} or context.http_status >= 500
            else "permanent_dependency"
        )
    if observed.actual_model is not None and observed.actual_model != send.target.model:
        category, reason = "permanent_dependency", "model.actual_model_mismatch"
    return ModelCallReceipt(
        call_key=request.call_key,
        request_hash=request.request_hash,
        attempt=send.attempt,
        outcome="failed",
        provider_key=send.target.provider_profile,
        requested_target=send.target.target_key,
        actual_model=observed.actual_model,
        provider_request_id=observed.provider_request_id,
        sent_at=send.sent_at,
        received_at=context.received_at,
        usage=observed.usage,
        cost=observed.cost,
        error=GatewayError.model_validate({"category": category, "reason_code": reason}),
    )
