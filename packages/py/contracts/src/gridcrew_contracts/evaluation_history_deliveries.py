"""Content-free comparison of three delivery payloads, never full History privacy."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract
from gridcrew_contracts.evaluation import CaseId

type HistoryDeliveryViolation = Literal[
    "delivery_result_differs_original",
    "record_result_input_differs_original",
    "workflow_result_differs_original",
]
type HistoryDeliveryUnverified = Literal[
    "original_delivery_receipt_unavailable",
    "delivery_result_absent",
    "delivery_result_original_unavailable",
    "record_result_input_absent",
    "record_result_input_original_unavailable",
    "workflow_result_absent",
    "workflow_result_original_unavailable",
]
Count = Annotated[int, Field(strict=True, ge=0, le=8192)]


class HistoryDeliveryContentObservation(FrozenContract):
    profile: Literal["gridcrew.evaluation.history-delivery-contents.v1"] = (
        "gridcrew.evaluation.history-delivery-contents.v1"
    )
    run_id: UUID
    run_checksum: Checksum
    round_number: Annotated[int, Field(strict=True, ge=1, le=3)]
    case_id: CaseId
    task_id: UUID
    native_source_checksum: Checksum
    delivery_source_checksum: Checksum
    original_receipt_checksum: Checksum | None
    verifier_checksum: Checksum
    status: Literal["verified", "differs_original", "not_recheckable"]
    delivery_result_count: Count
    delivery_result_observed_count: Count
    delivery_result_matched_count: Count
    record_result_input_count: Count
    record_result_input_observed_count: Count
    record_result_input_matched_count: Count
    workflow_result_count: Annotated[int, Field(strict=True, ge=0, le=32)]
    workflow_result_observed_count: Annotated[int, Field(strict=True, ge=0, le=32)]
    workflow_result_matched_count: Annotated[int, Field(strict=True, ge=0, le=32)]
    violation_codes: tuple[HistoryDeliveryViolation, ...] = Field(default=(), max_length=3)
    unverified_codes: tuple[HistoryDeliveryUnverified, ...] = Field(default=(), max_length=7)
    coverage: Literal["delivery_result_record_input_workflow_result_only"] = Field(
        default="delivery_result_record_input_workflow_result_only",
        description=(
            "Compares DELIVER result, RecordTaskResultInput.result and Workflow result only. "
            "The record wrapper and preparation result require separate verification."
        ),
    )
    full_history_privacy: Literal["not_established"] = "not_established"
    case_privacy: Literal["not_established"] = "not_established"

    @model_validator(mode="after")
    def bounded_comparison(self) -> Self:
        groups = (
            (
                self.delivery_result_count,
                self.delivery_result_observed_count,
                self.delivery_result_matched_count,
            ),
            (
                self.record_result_input_count,
                self.record_result_input_observed_count,
                self.record_result_input_matched_count,
            ),
            (
                self.workflow_result_count,
                self.workflow_result_observed_count,
                self.workflow_result_matched_count,
            ),
        )
        if any(not matched <= observed <= count for count, observed, matched in groups):
            raise ValueError("Delivery payload comparison counts are inconsistent")
        for codes in (self.violation_codes, self.unverified_codes):
            if tuple(sorted(set(codes))) != codes:
                raise ValueError("Delivery payload observation codes must be unique and ordered")
        expected = (
            "differs_original"
            if self.violation_codes
            else "not_recheckable"
            if self.unverified_codes
            else "verified"
        )
        if self.status != expected:
            raise ValueError("Known delivery differences must survive incomplete coverage")
        if self.status == "verified" and (
            self.original_receipt_checksum is None
            or any(not count or matched != count for count, _, matched in groups)
        ):
            raise ValueError("Verified delivery payloads require all three original surfaces")
        if self.original_receipt_checksum is None and any(matched for _, _, matched in groups):
            raise ValueError("Delivery payload matches require their independent original receipt")
        return self
