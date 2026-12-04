"""Private content proofs. Raw documents, parameters and candidate text are not exported."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract
from gridcrew_contracts.evaluation_capabilities import EvaluationCaseCapabilitySources


class HistoricalCapabilityContent(FrozenContract):
    result_id: UUID
    verification: Literal["verified", "not_recheckable"]
    output_bytes: Annotated[int, Field(strict=True, ge=1, le=131072)] | None = None
    parameter_checksum: Checksum | None = None
    raw_response_checksum: Checksum | None = None
    # Even a matching stored HTTP body does not establish an independent service journal.
    service_journal_verification: Literal["not_verified"] = "not_verified"

    @model_validator(mode="after")
    def concrete_proof(self) -> Self:
        if self.verification == "verified":
            if self.output_bytes is None or self.parameter_checksum is None:
                raise ValueError("Verified content requires byte and parameter proofs")
        elif any(
            v is not None
            for v in (self.output_bytes, self.parameter_checksum, self.raw_response_checksum)
        ):
            raise ValueError("Unrecheckable content cannot carry verified fields")
        return self


class HistoricalPublicationContent(FrozenContract):
    registration_id: UUID
    kind: Literal["publication_preview", "publication"]
    verification: Literal[
        "captured_graph_verified",
        "not_recheckable",
        "not_sent",
        "outcome_unknown",
        "physical_receipt_only",
    ]
    native_result_recorded: Annotated[bool, Field(strict=True)]
    evidence_id: UUID | None = None
    raw_checksum: Checksum | None = None
    parameter_checksum: Checksum | None = None
    output_checksum: Checksum | None = None
    # Stored approval provenance and physical response bytes do not prove a child
    # Workflow outcome or independent service journal. Neither is a passing score.
    approval_verification: Literal[
        "not_applicable", "stored_subject_only", "native_outcome_verified"
    ] = "not_applicable"
    approval_native_checksum: Checksum | None = None
    service_journal_verification: Literal["not_verified"] = "not_verified"

    @model_validator(mode="after")
    def actual_capture(self) -> Self:
        if (self.approval_verification == "native_outcome_verified") != (
            self.approval_native_checksum is not None
        ):
            raise ValueError("Native approval verification requires its actual source checksum")
        if self.verification == "captured_graph_verified" and any(
            v is None for v in (self.evidence_id, self.raw_checksum, self.parameter_checksum)
        ):
            raise ValueError("Captured graph requires actual Evidence and byte proofs")
        return self


class EvaluationCaseContentSources(FrozenContract):
    profile: Literal["gridcrew.evaluation.case-content-sources.v1"] = (
        "gridcrew.evaluation.case-content-sources.v1"
    )
    capabilities: EvaluationCaseCapabilitySources
    verifier_checksum: Checksum
    contents: tuple[HistoricalCapabilityContent, ...] = Field(max_length=384)
    publications: tuple[HistoricalPublicationContent, ...] = Field(default=(), max_length=128)
    # Publication/preview graphs have their own reader; never infer success from inventory.
    pending_publication_registration_ids: tuple[UUID, ...] = Field(max_length=128)
    assessment: Literal["not_scored"] = "not_scored"
