"""Activity-local byte codecs for read-side proof; original wire codecs stay unchanged."""

from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_contracts.model_input_estimates import ModelInputTokenEstimate
from gridcrew_contracts.model_sending import ModelInputTokenCount
from gridcrew_contracts.model_targets import ModelTargetDescriptor

from gridcrew_model_gateway.http_transport import encode_chat_payload
from gridcrew_model_gateway.input_estimates import (
    encode_estimated_chat_payload,
    estimate_chat_input,
    model_input_estimator_checksum,
)
from gridcrew_model_gateway.read_derivation_scope import derive_read_bytes, read_derivations_active


def _parts(
    request: ModelCallRequest, target: ModelTargetDescriptor, messages: bytes
) -> tuple[bytes, ...]:
    # Full values, not the caller's claimed hash; no credential value is accepted.
    return request.model_dump_json().encode(), target.model_dump_json().encode(), messages


def encode_chat_payload_for_read(
    request: ModelCallRequest,
    target: ModelTargetDescriptor,
    messages_json: bytes,
    token_count: ModelInputTokenCount,
) -> bytes:
    def build() -> bytes:
        return encode_chat_payload(request, target, messages_json, token_count)

    if not read_derivations_active() or (
        type(request) is not ModelCallRequest
        or type(target) is not ModelTargetDescriptor
        or type(messages_json) is not bytes
        or type(token_count) is not ModelInputTokenCount
    ):
        return build()
    return derive_read_bytes(
        "model.read.complete-encoding.v1",
        (*_parts(request, target, messages_json), token_count.model_dump_json().encode()),
        build,
    )


def encode_estimated_chat_payload_for_read(
    request: ModelCallRequest,
    target: ModelTargetDescriptor,
    messages_json: bytes,
    estimate: ModelInputTokenEstimate,
    *,
    enabled: bool = False,
) -> bytes:
    def build() -> bytes:
        return encode_estimated_chat_payload(
            request, target, messages_json, estimate, enabled=enabled
        )

    if (
        enabled is not True
        or not read_derivations_active()
        or (
            type(request) is not ModelCallRequest
            or type(target) is not ModelTargetDescriptor
            or type(messages_json) is not bytes
            or type(estimate) is not ModelInputTokenEstimate
        )
    ):
        return build()
    fingerprint = model_input_estimator_checksum()
    if estimate.estimator_checksum != fingerprint:
        return build()
    result = derive_read_bytes(
        "model.read.estimated-encoding.v1",
        (
            *_parts(request, target, messages_json),
            estimate.model_dump_json().encode(),
            fingerprint.encode(),
        ),
        build,
    )
    # Source/code drift must still trigger the original complete recomputation.
    return result if model_input_estimator_checksum() == fingerprint else build()


class VisibleChatReadEstimator:
    """Retain fresh algorithm identity; reuse only deterministic visible-input bytes."""

    def estimate(
        self, request: ModelCallRequest, target: ModelTargetDescriptor, messages_json: bytes
    ) -> ModelInputTokenEstimate:
        if not read_derivations_active() or (
            type(request) is not ModelCallRequest
            or type(target) is not ModelTargetDescriptor
            or type(messages_json) is not bytes
        ):
            return estimate_chat_input(request, target, messages_json)
        fingerprint = model_input_estimator_checksum()

        def build() -> bytes:
            value = estimate_chat_input(request, target, messages_json)
            return value.model_dump_json().encode()

        raw = derive_read_bytes(
            "model.read.visible-estimate.v1",
            (*_parts(request, target, messages_json), fingerprint.encode()),
            build,
        )
        value = ModelInputTokenEstimate.model_validate_json(raw)
        if (
            value.estimator_checksum != fingerprint
            or model_input_estimator_checksum() != fingerprint
        ):
            return estimate_chat_input(request, target, messages_json)
        return value
