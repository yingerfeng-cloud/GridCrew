"""Finite observation of continuation registration values, never complete privacy."""

from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from gridcrew_contracts.assembly import FrozenContract

Count = Annotated[int, Field(strict=True, ge=0, le=8192)]
type RegistrationViolation = Literal[
    "run_registration_request_differs_original",
    "run_registration_result_not_null",
    "run_registration_on_initial_run",
]
type RegistrationUnverified = Literal[
    "run_registration_request_native_unavailable",
    "run_registration_request_original_unavailable",
    "run_registration_result_native_unavailable",
    "run_registration_completion_unavailable",
]


class HistoryRunRegistrationObservation(FrozenContract):
    profile: Literal["gridcrew.evaluation.history-run-registration.v1"] = (
        "gridcrew.evaluation.history-run-registration.v1"
    )
    required_run_count: Count
    satisfied_run_count: Count
    activity_count: Count
    request_observed_count: Count
    request_matched_count: Count
    completed_count: Count
    result_observed_count: Count
    null_result_count: Count
    status: Literal["verified", "not_applicable", "differs_original", "not_recheckable"]
    violation_codes: tuple[RegistrationViolation, ...] = Field(default=(), max_length=3)
    unverified_codes: tuple[RegistrationUnverified, ...] = Field(default=(), max_length=4)
    full_history_privacy: Literal["not_established"] = "not_established"

    @model_validator(mode="after")
    def complete_inventory(self) -> Self:
        if not (
            self.request_matched_count <= self.request_observed_count <= self.activity_count
            and self.null_result_count
            <= self.result_observed_count
            <= self.completed_count
            <= self.activity_count
            and self.satisfied_run_count <= min(self.required_run_count, self.null_result_count)
        ):
            raise ValueError("Run registration counts exceed the complete native inventory")
        for codes in (self.violation_codes, self.unverified_codes):
            if tuple(sorted(set(codes))) != codes:
                raise ValueError("Run registration observation codes must be unique and ordered")
        expected = (
            "differs_original"
            if self.violation_codes
            else "not_recheckable"
            if self.unverified_codes
            or self.satisfied_run_count != self.required_run_count
            or self.request_matched_count != self.activity_count
            or self.null_result_count != self.completed_count
            else "not_applicable"
            if self.required_run_count == self.activity_count == 0
            else "verified"
        )
        if self.status != expected:
            raise ValueError("Run registration status contradicts its actual observations")
        return self
