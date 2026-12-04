"""Supplementary diagnostic test calculations; original metering and bills stay unknown."""

from typing import Literal, Self
from uuid import UUID, uuid5

from pydantic import AwareDatetime, model_validator

from gridcrew_contracts.assembly import AssetScopeContract, Checksum, FrozenContract
from gridcrew_contracts.gateways import TokenUsage
from gridcrew_contracts.model_charges import CnyCharge
from gridcrew_contracts.model_reference_prices import ModelReferencePriceDocument

CALIBRATION_TEST_COST_KIND = "model_calibration_test_cost_v1"
CALIBRATION_TEST_COST_SOURCE = "gridcrew.model.calibration.test-cost.v1"
CALIBRATION_TEST_COST_VERSION = "gridcrew-calibration-test-cost-v1"
_NAMESPACE = UUID("59f4c313-47fb-5209-b7da-a2be360f03bd")


class CalibrationTestCostDocument(FrozenContract):
    profile: Literal["gridcrew.model.calibration.test-cost.v1"] = (
        "gridcrew.model.calibration.test-cost.v1"
    )
    scope: AssetScopeContract
    run_id: UUID
    task_id: UUID
    call_id: UUID
    operation_id: UUID
    reservation_id: UUID
    plan_checksum: Checksum
    plan_reference_price_checksum: Checksum
    input_evidence_id: UUID
    input_checksum: Checksum
    output_evidence_id: UUID
    output_checksum: Checksum
    response_checksum: Checksum
    price: ModelReferencePriceDocument
    usage: TokenUsage
    sending_fence: Literal["original_immutable_calibration_stop"] = (
        "original_immutable_calibration_stop"
    )
    stop_reason: Literal["framing_unverified"] = "framing_unverified"
    fenced_at: AwareDatetime
    basis: Literal["observed_totals_times_pinned_public_reference"] = (
        "observed_totals_times_pinned_public_reference"
    )
    currency: Literal["CNY"] = "CNY"
    calculated_amount_cny: CnyCharge
    metering_status: Literal["unverified"] = "unverified"
    actual_cost_status: Literal["unknown"] = "unknown"
    actual_amount_cny: None = None
    collector_principal_id: UUID

    @model_validator(mode="after")
    def known_usage(self) -> Self:
        if (
            self.usage.input_tokens is None
            or self.usage.output_tokens is None
            or not 0 < self.usage.input_tokens <= 8000
            or not 0 < self.usage.output_tokens <= 64
        ):
            raise ValueError("Diagnostic calculation requires bounded reported usage")
        return self

    def evidence_id(self) -> UUID:
        return uuid5(_NAMESPACE, f"{self.scope.tenant_id}:{self.reservation_id}")
