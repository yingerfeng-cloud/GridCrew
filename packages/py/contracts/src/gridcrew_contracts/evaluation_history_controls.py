"""Safe complete control-carrier counts; neither original requests nor privacy approval."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract
from gridcrew_contracts.evaluation import CaseId

type ControlCarrier = Literal[
    "compensate_request", "compensate_result", "pending_request", "pending_result"
]
CARRIERS: tuple[ControlCarrier, ...] = (
    "compensate_request",
    "compensate_result",
    "pending_request",
    "pending_result",
)
type ControlViolation = Literal[
    "compensate_request_differs_original",
    "compensate_result_differs_original",
    "pending_request_differs_original",
    "pending_result_differs_original",
]
type ControlUnverified = Literal[
    "compensate_request_native_unavailable",
    "compensate_request_original_unavailable",
    "compensate_result_native_unavailable",
    "compensate_result_original_unavailable",
    "pending_request_native_unavailable",
    "pending_request_original_unavailable",
    "pending_result_native_unavailable",
    "pending_result_original_unavailable",
    "control_original_inventory_unmatched",
]
Count = Annotated[int, Field(strict=True, ge=0, le=8192)]


class HistoryControlCarrierCounts(FrozenContract):
    carrier: ControlCarrier
    expected: Count
    observed: Count
    matched: Count

    @model_validator(mode="after")
    def ordered(self) -> Self:
        if not self.matched <= self.observed <= self.expected:
            raise ValueError("Control carrier counts exceed their native inventory")
        return self


class HistoryControlContentObservation(FrozenContract):
    profile: Literal["gridcrew.evaluation.history-control-contents.v1"] = (
        "gridcrew.evaluation.history-control-contents.v1"
    )
    run_id: UUID
    run_checksum: Checksum
    round_number: Annotated[int, Field(strict=True, ge=1, le=3)]
    case_id: CaseId
    task_id: UUID
    native_source_checksum: Checksum
    control_source_checksum: Checksum
    verifier_checksum: Checksum
    carriers: tuple[HistoryControlCarrierCounts, ...] = Field(min_length=4, max_length=4)
    status: Literal["verified", "not_applicable", "differs_original", "not_recheckable"]
    violation_codes: tuple[ControlViolation, ...] = Field(default=(), max_length=4)
    unverified_codes: tuple[ControlUnverified, ...] = Field(default=(), max_length=9)
    full_history_privacy: Literal["not_established"] = "not_established"
    case_privacy: Literal["not_established"] = "not_established"

    @model_validator(mode="after")
    def consistent(self) -> Self:
        if tuple(row.carrier for row in self.carriers) != CARRIERS:
            raise ValueError("Control observation requires all four carrier inventories")
        for codes in (self.violation_codes, self.unverified_codes):
            if tuple(sorted(set(codes))) != codes:
                raise ValueError("Control observation codes must be unique and ordered")
        total = sum(c.expected for c in self.carriers)
        if self.status != (
            "differs_original"
            if self.violation_codes
            else "not_recheckable"
            if self.unverified_codes or any(c.matched != c.expected for c in self.carriers)
            else "not_applicable"
            if not total
            else "verified"
        ):
            raise ValueError("Control content status contradicts its actual observations")
        return self
