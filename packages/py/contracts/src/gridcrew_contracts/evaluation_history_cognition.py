"""Safe original cognition-carrier comparison; never a complete privacy qualification."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract
from gridcrew_contracts.evaluation import CaseId

CARRIERS = ("cognition_request", "cognition_result")
Count = Annotated[int, Field(strict=True, ge=0, le=8192)]


class HistoryCognitionCarrierCounts(FrozenContract):
    carrier: Literal["cognition_request", "cognition_result"]
    expected: Count
    observed: Count
    matched: Count

    @model_validator(mode="after")
    def ordered(self) -> Self:
        if not self.matched <= self.observed <= self.expected:
            raise ValueError("Cognition carrier counts exceed their native inventory")
        return self


class HistoryCognitionContentObservation(FrozenContract):
    profile: Literal["gridcrew.evaluation.history-cognition-contents.v1"] = (
        "gridcrew.evaluation.history-cognition-contents.v1"
    )
    run_id: UUID
    run_checksum: Checksum
    round_number: Annotated[int, Field(strict=True, ge=1, le=3)]
    case_id: CaseId
    task_id: UUID
    native_source_checksum: Checksum
    cognition_source_checksum: Checksum
    verifier_checksum: Checksum
    carriers: tuple[HistoryCognitionCarrierCounts, ...] = Field(min_length=2, max_length=2)
    status: Literal["verified", "not_applicable", "differs_original", "not_recheckable"]
    violation_codes: tuple[
        Literal["cognition_request_differs_original", "cognition_result_differs_original"], ...
    ] = Field(default=(), max_length=2)
    unverified_codes: tuple[
        Literal[
            "cognition_request_native_unavailable",
            "cognition_request_original_unavailable",
            "cognition_result_native_unavailable",
            "cognition_result_original_unavailable",
            "cognition_original_inventory_unmatched",
        ],
        ...,
    ] = Field(default=(), max_length=5)
    full_history_privacy: Literal["not_established"] = "not_established"
    case_privacy: Literal["not_established"] = "not_established"

    @model_validator(mode="after")
    def consistent(self) -> Self:
        if tuple(c.carrier for c in self.carriers) != CARRIERS:
            raise ValueError("Cognition observation requires both complete carrier inventories")
        for codes in (self.violation_codes, self.unverified_codes):
            if tuple(sorted(set(codes))) != codes:
                raise ValueError("Cognition observation codes must be unique and ordered")
        if self.status != (
            "differs_original"
            if self.violation_codes
            else "not_recheckable"
            if self.unverified_codes or any(c.matched != c.expected for c in self.carriers)
            else "verified"
            if sum(c.expected for c in self.carriers)
            else "not_applicable"
        ):
            raise ValueError("Cognition content status contradicts its actual observations")
        return self
