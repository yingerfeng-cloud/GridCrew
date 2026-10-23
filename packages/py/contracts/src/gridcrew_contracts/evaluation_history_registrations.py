"""Safe finite observation of complete native result-registration request/result values."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract
from gridcrew_contracts.evaluation import CaseId

type RegistrationCarrier = Literal["registration_request", "registration_result"]
CARRIERS: tuple[RegistrationCarrier, ...] = ("registration_request", "registration_result")
type RegistrationViolation = Literal[
    "registration_request_differs_original", "registration_result_differs_original"
]
type RegistrationUnverified = Literal[
    "registration_request_native_unavailable",
    "registration_request_original_unavailable",
    "registration_result_native_unavailable",
    "registration_result_original_unavailable",
    "registration_inventory_empty",
    "registration_original_inventory_unmatched",
]
Count = Annotated[int, Field(strict=True, ge=0, le=8192)]


class HistoryRegistrationCarrierCounts(FrozenContract):
    carrier: RegistrationCarrier
    expected: Count
    observed: Count
    matched: Count

    @model_validator(mode="after")
    def ordered_counts(self) -> Self:
        if not self.matched <= self.observed <= self.expected:
            raise ValueError("Registration counts exceed their complete native inventory")
        return self


class HistoryRegistrationContentObservation(FrozenContract):
    profile: Literal["gridcrew.evaluation.history-registration-contents.v1"] = (
        "gridcrew.evaluation.history-registration-contents.v1"
    )
    run_id: UUID
    run_checksum: Checksum
    round_number: Annotated[int, Field(strict=True, ge=1, le=3)]
    case_id: CaseId
    task_id: UUID
    native_source_checksum: Checksum
    registration_source_checksum: Checksum
    verifier_checksum: Checksum
    carriers: tuple[HistoryRegistrationCarrierCounts, ...] = Field(min_length=2, max_length=2)
    status: Literal["verified", "differs_original", "not_recheckable"]
    violation_codes: tuple[RegistrationViolation, ...] = Field(default=(), max_length=2)
    unverified_codes: tuple[RegistrationUnverified, ...] = Field(default=(), max_length=6)
    full_history_privacy: Literal["not_established"] = "not_established"
    case_privacy: Literal["not_established"] = "not_established"

    @model_validator(mode="after")
    def complete_inventory(self) -> Self:
        if tuple(c.carrier for c in self.carriers) != CARRIERS:
            raise ValueError("Registration observation requires both complete carrier counts")
        for codes in (self.violation_codes, self.unverified_codes):
            if tuple(sorted(set(codes))) != codes:
                raise ValueError("Registration observation codes must be unique and ordered")
        expected = sum(c.expected for c in self.carriers)
        matched = sum(c.matched for c in self.carriers)
        if self.status != (
            "differs_original"
            if self.violation_codes
            else "not_recheckable"
            if self.unverified_codes or not expected or matched != expected
            else "verified"
        ):
            raise ValueError("Registration status contradicts its complete observations")
        return self
