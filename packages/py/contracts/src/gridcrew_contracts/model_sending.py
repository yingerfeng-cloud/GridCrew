"""Private sender ports. Prepared input comes from a trusted server builder, never an API body."""

from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID

from pydantic import SecretStr

from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_contracts.model_observations import ModelWireContext
from gridcrew_contracts.model_targets import ModelTargetDescriptor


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
    # The trusted builder must count the exact model's messages and protocol framing.
    # This private value is not an authorization assertion and cannot replace egress proof.
    input_token_upper_bound: int
    credential: SecretStr = field(repr=False)


@dataclass(frozen=True, slots=True)
class CapturedModelExchange:
    context: ModelWireContext = field(repr=False)
    body: bytes = field(repr=False)
