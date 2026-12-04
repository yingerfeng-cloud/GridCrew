"""Private input estimates; never a complete count, charge or send authorization."""

from dataclasses import dataclass, field
from typing import Annotated, Final, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, SecretStr

from gridcrew_contracts.assembly import Checksum, FrozenContract, PositiveInteger
from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_contracts.model_sending import (
    ModelInputBinding,
    ModelInputEnvelopeDocument,
    PreparedModelExchange,
)
from gridcrew_contracts.model_targets import ModelTargetDescriptor

MODEL_INPUT_ESTIMATOR_PROFILE: Final = "gridcrew.model.visible-utf8-estimate.v1"


class ModelInputTokenEstimate(FrozenContract):
    profile: Literal["gridcrew.model.visible-utf8-estimate.v1"] = MODEL_INPUT_ESTIMATOR_PROFILE
    request_hash: Checksum
    target: ModelTargetDescriptor = Field(repr=False)
    messages_checksum: Checksum
    payload_checksum: Checksum
    estimator_checksum: Checksum
    visible_request_bytes: Annotated[int, Field(strict=True, ge=1, le=262144)]
    estimated_input_tokens: PositiveInteger
    measurement: Literal["estimated"] = "estimated"
    chat_framing: Literal["unverified"] = "unverified"


class EstimatedModelInputBinding(FrozenContract):
    """Separate persisted-input binding; never put an estimate in token_count_checksum."""

    profile: Literal["gridcrew.model.estimated-input-binding.v1"] = (
        "gridcrew.model.estimated-input-binding.v1"
    )
    tenant_id: UUID
    call_id: UUID
    attempt: Annotated[int, Field(strict=True, ge=1, le=6)]
    fence: PositiveInteger
    request_hash: Checksum
    evidence_id: UUID
    evidence_checksum: Checksum
    messages_checksum: Checksum
    payload_checksum: Checksum
    input_estimate_checksum: Checksum


class EstimatedModelInputEnvelopeDocument(FrozenContract):
    """Original bytes with an explicit estimate, never a v1 complete-count proof."""

    profile: Literal["gridcrew.model.input-envelope.v2"] = "gridcrew.model.input-envelope.v2"
    tenant_id: UUID
    call_id: UUID
    attempt: Annotated[int, Field(strict=True, ge=1, le=6)]
    fence: PositiveInteger
    request_hash: Checksum
    input_estimate: ModelInputTokenEstimate
    captured_at: AwareDatetime
    payload_checksum: Checksum
    object_key: Annotated[str, Field(min_length=1, max_length=1024)]
    body_checksum: Checksum
    body_bytes: Annotated[int, Field(strict=True, ge=1, le=262144)]


@dataclass(frozen=True, slots=True)
class PreparedEstimatedModelExchange:
    request: ModelCallRequest = field(repr=False)
    target: ModelTargetDescriptor = field(repr=False)
    messages_json: bytes = field(repr=False)
    estimate: ModelInputTokenEstimate
    credential: SecretStr = field(repr=False)
    input_binding: EstimatedModelInputBinding | None = None


type ModelPreparedInput = PreparedModelExchange | PreparedEstimatedModelExchange
type ModelInputEvidenceBinding = ModelInputBinding | EstimatedModelInputBinding
type ModelInputEnvelope = ModelInputEnvelopeDocument | EstimatedModelInputEnvelopeDocument
