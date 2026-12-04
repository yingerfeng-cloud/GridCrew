"""Deterministic visible-input heuristic and disabled-by-default estimated wire encoding.

This is not a vendor tokenizer or a bound on hidden chat framing. No credentials,
network, database or runtime settings are read. Existing transports still require
the original complete-count type; enabling a pure encoder cannot start a send.
"""

import hashlib
import json
from importlib.resources import files

from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_contracts.model_input_estimates import (
    MODEL_INPUT_ESTIMATOR_PROFILE,
    ModelInputTokenEstimate,
)
from gridcrew_contracts.model_targets import ModelTargetDescriptor

from gridcrew_model_gateway.http_transport import (
    ModelTransportInputError,
    _encode_text_chat_payload,
)


def model_input_estimator_checksum() -> str:
    digest = hashlib.sha256(MODEL_INPUT_ESTIMATOR_PROFILE.encode() + b"\0")
    for package, name in (
        ("gridcrew_contracts", "model_input_estimates.py"),
        ("gridcrew_contracts", "acceptance_decisions.py"),
        ("gridcrew_contracts", "acceptance_wire_v3.py"),
        ("gridcrew_model_gateway", "input_estimates.py"),
        ("gridcrew_model_gateway", "http_transport.py"),
        ("gridcrew_model_gateway", "native_output.py"),
        ("gridcrew_model_gateway", "native_catalog.py"),
        ("gridcrew_model_gateway", "native_context.py"),
        ("gridcrew_model_gateway", "native_wire_metadata.py"),
        ("gridcrew_model_gateway", "native_arguments.py"),
    ):
        digest.update((package + "/" + name).encode() + b"\0")
        digest.update(hashlib.sha256(files(package).joinpath(name).read_bytes()).digest())
    return digest.hexdigest()


def estimate_chat_input(
    request: ModelCallRequest, target: ModelTargetDescriptor, messages_json: bytes
) -> ModelInputTokenEstimate:
    """Estimate the exact visible body, preserving estimates above the request limit.

    UTF-8 bytes / 3, plus 512 fixed and 24 per message, is a versioned heuristic.
    Its margins are engineering assumptions, not provider guarantees. The later
    usage gate must enforce actual limits before accepting a model decision.
    """
    if not isinstance(messages_json, bytes):
        raise ModelTransportInputError("bounded_messages_required")
    body = _encode_text_chat_payload(request, target, messages_json, regular_service_tier=True)
    message_count = len(json.loads(body)["messages"])
    estimated_tokens = (len(body) + 2) // 3 + 512 + 24 * message_count
    return ModelInputTokenEstimate(
        request_hash=request.request_hash,
        target=target,
        messages_checksum=hashlib.sha256(messages_json).hexdigest(),
        payload_checksum=hashlib.sha256(body).hexdigest(),
        estimator_checksum=model_input_estimator_checksum(),
        visible_request_bytes=len(body),
        estimated_input_tokens=estimated_tokens,
    )


def encode_estimated_chat_payload(
    request: ModelCallRequest,
    target: ModelTargetDescriptor,
    messages_json: bytes,
    estimate: ModelInputTokenEstimate,
    *,
    enabled: bool = False,
) -> bytes:
    """Prepare bytes only after explicit mode selection and complete recomputation.

    The physical transport also requires explicit selection. Budget, usage and
    worker integration must be completed before real activation.
    """
    if enabled is not True:
        raise ModelTransportInputError("estimated_input_mode_disabled")
    if not isinstance(estimate, ModelInputTokenEstimate):
        raise ModelTransportInputError("typed_input_estimate_required")
    actual = estimate_chat_input(request, target, messages_json)
    if estimate != actual:
        raise ModelTransportInputError("input_estimate_differs_from_exact_request")
    if estimate.estimated_input_tokens > request.max_input_tokens:
        raise ModelTransportInputError("estimated_input_limit_exceeded")
    return _encode_text_chat_payload(request, target, messages_json, regular_service_tier=True)


class VisibleChatInputEstimator:
    """Injectable local estimator; constructing it does not enable any runtime path."""

    def estimate(
        self,
        request: ModelCallRequest,
        target: ModelTargetDescriptor,
        messages_json: bytes,
    ) -> ModelInputTokenEstimate:
        return estimate_chat_input(request, target, messages_json)
