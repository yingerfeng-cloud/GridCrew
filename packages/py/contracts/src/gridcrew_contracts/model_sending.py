"""Private sender ports. Prepared input comes from a trusted server builder, never an API body."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, SecretStr, field_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract, LogicalKey, PositiveInteger
from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_contracts.model_observations import ModelWireContext
from gridcrew_contracts.model_targets import ModelTargetDescriptor


class ModelInputTokenCount(FrozenContract):
    """Private local counter result, not public evidence or an authorization assertion."""

    request_hash: Checksum
    target: ModelTargetDescriptor = Field(repr=False)
    messages_checksum: Checksum
    tokenizer_profile: LogicalKey
    tokenizer_profile_checksum: Checksum
    input_token_upper_bound: PositiveInteger
    includes_chat_framing: bool

    @field_validator("includes_chat_framing", mode="before")
    @classmethod
    def require_actual_framing(cls, value: object) -> bool:
        if value is not True:
            raise ValueError("complete chat framing must be counted")
        return True


class ModelInputBinding(FrozenContract):
    tenant_id: UUID
    call_id: UUID
    attempt: Annotated[int, Field(strict=True, ge=1, le=6)]
    fence: PositiveInteger
    request_hash: Checksum
    evidence_id: UUID
    evidence_checksum: Checksum
    messages_checksum: Checksum
    payload_checksum: Checksum
    token_count_checksum: Checksum


class ModelInputEnvelopeDocument(FrozenContract):
    profile: Literal["gridcrew.model.input-envelope.v1"] = "gridcrew.model.input-envelope.v1"
    tenant_id: UUID
    call_id: UUID
    attempt: Annotated[int, Field(strict=True, ge=1, le=6)]
    fence: PositiveInteger
    request_hash: Checksum
    token_count: ModelInputTokenCount
    captured_at: AwareDatetime
    payload_checksum: Checksum
    object_key: Annotated[str, Field(min_length=1, max_length=1024)]
    body_checksum: Checksum
    body_bytes: Annotated[int, Field(strict=True, ge=1, le=262144)]


@dataclass(frozen=True, slots=True)
class ModelAttemptClaim:
    tenant_id: UUID
    call_id: UUID
    number: int
    fence: int
    token: UUID = field(repr=False)
    lease_until: datetime


@dataclass(frozen=True, slots=True)
class PreparedModelExchange:
    request: ModelCallRequest = field(repr=False)
    target: ModelTargetDescriptor = field(repr=False)
    messages_json: bytes = field(repr=False)
    token_count: ModelInputTokenCount
    credential: SecretStr = field(repr=False)
    input_binding: ModelInputBinding | None = None

    @property
    def input_token_upper_bound(self) -> int:
        return self.token_count.input_token_upper_bound


@dataclass(frozen=True, slots=True)
class CapturedModelExchange:
    context: ModelWireContext = field(repr=False)
    body: bytes = field(repr=False)
