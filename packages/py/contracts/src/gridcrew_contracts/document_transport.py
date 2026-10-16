"""Bounded metadata linking actual HTTP bytes to the formal Tool result and dispatch."""

from typing import Annotated, Literal, Self
from uuid import UUID, uuid5

from pydantic import AwareDatetime, ConfigDict, Field, field_validator, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract, PayloadReference, non_nil_uuid
from gridcrew_contracts.document_connector import OperationKey


class DocumentTransportDocument(FrozenContract):
    model_config = ConfigDict(hide_input_in_errors=True)
    schema_version: Literal[1] = 1
    result_id: UUID
    dispatch_id: UUID
    registration_id: UUID
    attempt_id: UUID
    task_id: UUID
    evidence_id: UUID
    raw_link_id: UUID
    dispatch_checksum: Checksum
    raw: PayloadReference
    raw_size_bytes: Annotated[int, Field(strict=True, ge=1, le=98304)]
    output_checksum: Checksum
    server_receipt_id: UUID
    operation_key: OperationKey
    collector_principal_id: UUID
    observed_at: AwareDatetime

    @field_validator("schema_version", mode="before")
    @classmethod
    def exact_version(cls, value: object) -> object:
        if type(value) is not int:
            raise ValueError("Document transport version must be an integer")
        return value

    @model_validator(mode="after")
    def concrete_result(self) -> Self:
        for name in (
            "result_id",
            "dispatch_id",
            "registration_id",
            "attempt_id",
            "task_id",
            "evidence_id",
            "raw_link_id",
            "server_receipt_id",
            "collector_principal_id",
        ):
            non_nil_uuid(getattr(self, name), name)
        if self.result_id != uuid5(self.attempt_id, "result") or self.dispatch_id != uuid5(
            self.attempt_id, "dispatch"
        ):
            raise ValueError("Document transport must use its original attempt identities")
        if self.evidence_id != uuid5(self.result_id, "evidence") or self.raw_link_id != uuid5(
            uuid5(self.attempt_id, "document-transport"), "raw-link"
        ):
            raise ValueError("Document transport must use its actual evidence and raw association")
        return self
