"""Original complete-chat reconstruction facts; not whole-chain privacy or execution rights."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract


class HistoricalModelMessage(FrozenContract):
    call_id: UUID
    request_hash: Checksum
    attempt: Annotated[int, Field(strict=True, ge=1, le=6)]
    original_input_evidence_id: UUID | None
    original_messages_checksum: Checksum | None
    reconstructed_messages_checksum: Checksum | None
    basis_checksum: Checksum | None
    repair_evidence_id: UUID | None
    verification: Literal["reconstructed_exact", "differs_original", "unavailable"]
    unavailable_reason: Literal["original_input_missing", "compiled_output_missing"] | None

    @model_validator(mode="after")
    def preserve_original(self) -> Self:
        original = self.original_messages_checksum
        if (self.original_input_evidence_id is None) != (original is None):
            raise ValueError("Original message identity requires its original checksum")
        if self.verification == "unavailable":
            if (
                self.unavailable_reason is None
                or self.reconstructed_messages_checksum is not None
                or self.basis_checksum is not None
                or (self.unavailable_reason == "original_input_missing") != (original is None)
            ):
                raise ValueError("Unavailable reconstruction must retain the missing source")
        elif (
            self.unavailable_reason is not None
            or original is None
            or self.reconstructed_messages_checksum is None
            or self.basis_checksum is None
            or (self.verification == "reconstructed_exact")
            != (original == self.reconstructed_messages_checksum)
        ):
            raise ValueError("Message reconstruction cannot relabel a changed original")
        return self


class EvaluationCaseMessageSources(FrozenContract):
    profile: Literal["gridcrew.evaluation.case-message-sources.v1"] = (
        "gridcrew.evaluation.case-message-sources.v1"
    )
    model_source_checksum: Checksum
    native_source_checksum: Checksum
    verifier_checksum: Checksum
    reader_checksum: Checksum
    messages: tuple[HistoricalModelMessage, ...] = Field(max_length=36)
    full_privacy_and_scope: Literal["not_established"] = "not_established"

    @model_validator(mode="after")
    def unique_sends(self) -> Self:
        if len({(v.call_id, v.attempt) for v in self.messages}) != len(self.messages):
            raise ValueError("Message reconstruction must preserve every distinct physical send")
        return self
