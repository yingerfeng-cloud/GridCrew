"""Content-free comparison of native preparation payloads to original SQL receipts."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract
from gridcrew_contracts.evaluation import CaseId

type PreparationCarrier = Literal[
    "initial_request",
    "initial_result",
    "resume_request",
    "resume_result",
    "restore_request",
    "restore_result",
]
CARRIERS: tuple[PreparationCarrier, ...] = (
    "initial_request",
    "initial_result",
    "resume_request",
    "resume_result",
    "restore_request",
    "restore_result",
)
type PreparationViolation = Literal[
    "initial_request_differs_original",
    "initial_result_differs_original",
    "resume_request_differs_original",
    "resume_result_differs_original",
    "restore_request_differs_original",
    "restore_result_differs_original",
]
type PreparationUnverified = Literal[
    "initial_request_native_unavailable",
    "initial_request_original_unavailable",
    "initial_result_native_unavailable",
    "initial_result_original_unavailable",
    "resume_request_native_unavailable",
    "resume_request_original_unavailable",
    "resume_result_native_unavailable",
    "resume_result_original_unavailable",
    "restore_request_native_unavailable",
    "restore_request_original_unavailable",
    "restore_result_native_unavailable",
    "restore_result_original_unavailable",
    "preparation_inventory_empty",
    "preparation_original_inventory_unmatched",
]
Count = Annotated[int, Field(strict=True, ge=0, le=8192)]


class HistoryPreparationCarrierCounts(FrozenContract):
    carrier: PreparationCarrier
    expected: Count
    observed: Count
    matched: Count

    @model_validator(mode="after")
    def ordered_counts(self) -> Self:
        if not self.matched <= self.observed <= self.expected:
            raise ValueError("Preparation content counts exceed their native inventory")
        return self


class HistoryPreparationContentObservation(FrozenContract):
    profile: Literal["gridcrew.evaluation.history-preparation-contents.v1"] = (
        "gridcrew.evaluation.history-preparation-contents.v1"
    )
    run_id: UUID
    run_checksum: Checksum
    round_number: Annotated[int, Field(strict=True, ge=1, le=3)]
    case_id: CaseId
    task_id: UUID
    native_source_checksum: Checksum
    preparation_source_checksum: Checksum
    verifier_checksum: Checksum
    carriers: tuple[HistoryPreparationCarrierCounts, ...] = Field(min_length=6, max_length=6)
    status: Literal["verified", "differs_original", "not_recheckable"]
    violation_codes: tuple[PreparationViolation, ...] = Field(default=(), max_length=6)
    unverified_codes: tuple[PreparationUnverified, ...] = Field(default=(), max_length=14)
    full_history_privacy: Literal["not_established"] = "not_established"
    case_privacy: Literal["not_established"] = "not_established"

    @model_validator(mode="after")
    def complete_inventory(self) -> Self:
        if tuple(row.carrier for row in self.carriers) != CARRIERS:
            raise ValueError("Preparation content observation requires all six carrier counts")
        for codes in (self.violation_codes, self.unverified_codes):
            if tuple(sorted(set(codes))) != codes:
                raise ValueError("Preparation observation codes must be unique and ordered")
        expected = sum(row.expected for row in self.carriers)
        matched = sum(row.matched for row in self.carriers)
        if self.status != (
            "differs_original"
            if self.violation_codes
            else "not_recheckable"
            if self.unverified_codes or expected == 0 or matched != expected
            else "verified"
        ):
            raise ValueError("Preparation content status contradicts its actual observations")
        return self
