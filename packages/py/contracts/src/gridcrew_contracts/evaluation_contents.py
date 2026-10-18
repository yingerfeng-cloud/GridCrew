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


class EvaluationCaseContentSources(FrozenContract):
    profile: Literal["gridcrew.evaluation.case-content-sources.v1"] = (
        "gridcrew.evaluation.case-content-sources.v1"
    )
    capabilities: EvaluationCaseCapabilitySources
    verifier_checksum: Checksum
    contents: tuple[HistoricalCapabilityContent, ...] = Field(max_length=384)
    # Publication/preview graphs have their own reader; never infer success from inventory.
    pending_publication_registration_ids: tuple[UUID, ...] = Field(max_length=128)
    assessment: Literal["not_scored"] = "not_scored"
