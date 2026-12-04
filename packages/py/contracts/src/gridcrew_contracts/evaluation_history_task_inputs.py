"""Content-free observation of complete start, continuation and checkpoint payloads."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract
from gridcrew_contracts.evaluation import CaseId
from gridcrew_contracts.evaluation_run_registrations import HistoryRunRegistrationObservation

type TaskInputCarrier = Literal[
    "workflow_start_input", "continue_as_new_input", "checkpoint_request", "checkpoint_result"
]
CARRIERS: tuple[TaskInputCarrier, ...] = (
    "workflow_start_input",
    "continue_as_new_input",
    "checkpoint_request",
    "checkpoint_result",
)
type TaskInputViolation = Literal[
    "workflow_start_input_differs_original",
    "continue_as_new_input_differs_original",
    "checkpoint_request_differs_original",
    "checkpoint_result_differs_original",
]
type TaskInputUnverified = Literal[
    "workflow_start_input_native_unavailable",
    "workflow_start_input_original_unavailable",
    "continue_as_new_input_native_unavailable",
    "continue_as_new_input_original_unavailable",
    "checkpoint_request_native_unavailable",
    "checkpoint_request_original_unavailable",
    "checkpoint_result_native_unavailable",
    "checkpoint_result_original_unavailable",
    "native_checkpoint_inventory_unavailable",
]
Count = Annotated[int, Field(strict=True, ge=0, le=8192)]


class HistoryTaskInputCarrierCounts(FrozenContract):
    carrier: TaskInputCarrier
    expected: Count
    observed: Count
    matched: Count

    @model_validator(mode="after")
    def ordered(self) -> Self:
        if not self.matched <= self.observed <= self.expected:
            raise ValueError("Task input counts exceed their complete native inventory")
        return self


class HistoryTaskInputContentObservation(FrozenContract):
    profile: Literal["gridcrew.evaluation.history-task-input-contents.v1"] = (
        "gridcrew.evaluation.history-task-input-contents.v1"
    )
    run_id: UUID
    run_checksum: Checksum
    round_number: Annotated[int, Field(strict=True, ge=1, le=3)]
    case_id: CaseId
    task_id: UUID
    native_source_checksum: Checksum
    preparation_source_checksum: Checksum
    verifier_checksum: Checksum
    carriers: tuple[HistoryTaskInputCarrierCounts, ...] = Field(min_length=4, max_length=4)
    status: Literal["verified", "differs_original", "not_recheckable"]
    violation_codes: tuple[TaskInputViolation, ...] = Field(default=(), max_length=4)
    unverified_codes: tuple[TaskInputUnverified, ...] = Field(default=(), max_length=9)
    full_history_privacy: Literal["not_established"] = "not_established"
    case_privacy: Literal["not_established"] = "not_established"
    run_registrations: HistoryRunRegistrationObservation | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def consistent(self) -> Self:
        if tuple(row.carrier for row in self.carriers) != CARRIERS:
            raise ValueError("Task input observation requires all four carrier inventories")
        if any(
            tuple(sorted(set(codes))) != codes
            for codes in (
                self.violation_codes,
                self.unverified_codes,
            )
        ):
            raise ValueError("Task input observation codes must be unique and ordered")
        count = sum(row.expected for row in self.carriers)
        registrations = self.run_registrations
        if self.status != (
            "differs_original"
            if self.violation_codes
            or (registrations is not None and registrations.status == "differs_original")
            else "not_recheckable"
            if self.unverified_codes
            or (registrations is not None and registrations.status == "not_recheckable")
            or count == 0
            or any(row.matched != row.expected for row in self.carriers)
            else "verified"
        ):
            raise ValueError("Task input status contradicts its original observations")
        return self
