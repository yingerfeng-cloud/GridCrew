"""Server-only send and transport observations; no public trust or model execution authority."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract
from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_contracts.model_authorizations import ModelAuthorizationBinding
from gridcrew_contracts.model_execution import ModelNativeSendWindow
from gridcrew_contracts.model_targets import ModelTargetDescriptor

Attempt = Annotated[int, Field(strict=True, ge=1, le=6)]
TransportError = Literal[
    "timeout", "connection_lost", "cancelled_after_send", "process_interrupted", "response_rejected"
]


class ModelSendSnapshot(FrozenContract):
    profile: Literal["gridcrew.model.send.v1"] = "gridcrew.model.send.v1"
    tenant_id: UUID
    call_id: UUID
    attempt: Attempt
    fence: Annotated[int, Field(strict=True, ge=1)]
    request_hash: Checksum
    target: ModelTargetDescriptor = Field(repr=False)
    sent_at: AwareDatetime
    authorization: ModelAuthorizationBinding | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    native_window: ModelNativeSendWindow | None = Field(
        default=None, exclude_if=lambda value: value is None, repr=False
    )


class ModelWireContext(FrozenContract):
    request: ModelCallRequest = Field(repr=False)
    send: ModelSendSnapshot = Field(repr=False)
    observed_at: AwareDatetime
    http_status: Annotated[int, Field(strict=True, ge=200, le=599)] | None = None
    received_at: AwareDatetime | None = None
    provider_request_id: Annotated[str, Field(min_length=1, max_length=256)] | None = Field(
        default=None, repr=False
    )
    transport_error: TransportError | None = None

    @model_validator(mode="after")
    def shape(self) -> Self:
        if (
            self.send.tenant_id != self.request.context.scope.tenant_id
            or self.send.request_hash != self.request.request_hash
            or self.observed_at < self.send.sent_at
            or self.send.sent_at >= self.request.deadline
        ):
            raise ValueError("wire observation differs from its send identity or time")
        if self.http_status is None:
            if (
                self.transport_error is None
                or self.received_at is not None
                or self.provider_request_id is not None
            ):
                raise ValueError("unknown exchange cannot claim an HTTP response")
        elif (
            self.transport_error is not None
            or self.received_at is None
            or not self.send.sent_at <= self.received_at <= self.observed_at
        ):
            raise ValueError("HTTP exchange needs bounded actual response timing")
        return self


class ModelObservationDocument(FrozenContract):
    profile: Literal["gridcrew.model.transport-observation.v1"] = (
        "gridcrew.model.transport-observation.v1"
    )
    tenant_id: UUID
    call_id: UUID
    attempt: Attempt
    send_checksum: Checksum
    request_hash: Checksum
    observed_at: AwareDatetime
    http_status: Annotated[int, Field(strict=True, ge=200, le=599)] | None
    received_at: AwareDatetime | None
    transport_error: TransportError | None
    provider_request_id_checksum: Checksum | None
    body_checksum: Checksum
    body_bytes: Annotated[int, Field(strict=True, ge=0, le=262144)]
    object_key: Annotated[str, Field(min_length=1, max_length=1024)]
    receipt_checksum: Checksum
