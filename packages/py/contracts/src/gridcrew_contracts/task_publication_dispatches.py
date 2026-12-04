"""Physical publication request/response facts; neither approval nor Task completion."""

import base64
import binascii
from typing import Annotated, Literal, Self
from uuid import UUID, uuid5

from pydantic import AwareDatetime, Field, field_validator, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract, non_nil_uuid
from gridcrew_contracts.task_agent import TaskAgentNativeAttempt

PUBLICATION_OPERATION = "task_publication_write"
PUBLICATION_SEND_OPERATION = "task_publication_http_send"


class TaskPublicationSendDocument(FrozenContract):
    registration_operation_id: UUID
    publication_operation_id: UUID
    sequence: Annotated[int, Field(strict=True, ge=1, le=4)]
    phase: Literal["lookup", "write"]
    request_checksum: Checksum
    intent_checksum: Checksum
    native: TaskAgentNativeAttempt
    actor_principal_id: UUID
    approval_id: UUID
    approval_subject_digest: Checksum
    preparation_checksum: Checksum
    authorized_at: AwareDatetime
    send_authorization_protocol: Literal["gridcrew.publication.send.v1"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @property
    def operation_id(self) -> UUID:
        return uuid5(self.registration_operation_id, f"publication-send:{self.sequence}")

    @model_validator(mode="after")
    def concrete_source(self) -> Self:
        for name in (
            "registration_operation_id",
            "publication_operation_id",
            "actor_principal_id",
            "approval_id",
        ):
            non_nil_uuid(getattr(self, name), name)
        if self.native.request_checksum != self.request_checksum:
            raise ValueError("Publication send must name its exact observed native request")
        return self


class TaskPublicationResponseDocument(FrozenContract):
    send_checksum: Checksum
    status: Literal[200, 404]
    raw_base64: Annotated[str, Field(min_length=4, max_length=10924, repr=False)]
    observed_at: AwareDatetime

    @field_validator("status", mode="before")
    @classmethod
    def strict_status(cls, value: object) -> object:
        if type(value) is not int:
            raise ValueError("Publication HTTP status must be an actual integer")
        return value

    @property
    def raw_response(self) -> bytes:
        return base64.b64decode(self.raw_base64, validate=True)

    @model_validator(mode="after")
    def bounded_wire_bytes(self) -> Self:
        try:
            raw = self.raw_response
        except (ValueError, binascii.Error):
            raise ValueError("Publication observation has invalid encoded bytes") from None
        if not 1 <= len(raw) <= 8192:
            raise ValueError("Publication observation exceeds its bounded receipt protocol")
        return self
