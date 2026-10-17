"""Observed usage and pinned-quote estimates are distinct from actual account charges."""

from typing import Annotated, Literal, Self
from uuid import UUID, uuid5

from pydantic import AwareDatetime, Field, field_validator, model_validator

from gridcrew_contracts.assembly import AssetScopeContract, Checksum, FrozenContract, non_nil_uuid
from gridcrew_contracts.gateways import TokenUsage
from gridcrew_contracts.model_charges import CnyCharge, ModelBillingEntry
from gridcrew_contracts.model_preparation import ModelTargetQuotePin
from gridcrew_contracts.model_targets import ModelTargetDescriptor

USAGE_KIND = "model_usage_estimate_v1"
USAGE_SOURCE = "gridcrew.model.usage-estimate.v1"
USAGE_NAMESPACE = UUID("5ceab6f3-6461-58b4-9031-fecaf7a69487")
UsageReason = Literal[
    "usage.estimated_from_pinned_quote",
    "usage.response_unavailable",
    "usage.totals_unavailable",
    "usage.preparation_unavailable",
    "usage.quote_unavailable",
    "usage.limit_exceeded",
    "usage.preparation_invalid",
    "usage.quote_invalid",
]


class ModelUsageEstimateDocument(FrozenContract):
    profile: Literal["gridcrew.model.usage-estimate.v1"] = "gridcrew.model.usage-estimate.v1"
    scope: AssetScopeContract
    task_id: UUID
    call_id: UUID
    operation_id: UUID
    reservation_id: UUID
    request_hash: Checksum
    attempt: Annotated[int, Field(strict=True, ge=1, le=6)]
    target: ModelTargetDescriptor = Field(repr=False)
    actual_model: Annotated[str, Field(min_length=1, max_length=256)] | None
    send_checksum: Checksum
    observation_evidence_id: UUID
    observation_checksum: Checksum
    receipt_checksum: Checksum
    preparation_checksum: Checksum | None
    quote_pin: ModelTargetQuotePin | None
    usage: TokenUsage
    currency: Literal["CNY"] = "CNY"
    status: Literal["estimated", "unknown"]
    estimated_amount_cny: CnyCharge | None = None
    actual_cost_status: Literal["unknown"] = "unknown"
    actual_amount_cny: None = None
    basis: Literal["observed_totals_times_pinned_quote_without_discounts"] = (
        "observed_totals_times_pinned_quote_without_discounts"
    )
    reason_code: UsageReason
    collector_principal_id: UUID
    observed_at: AwareDatetime

    @field_validator("estimated_amount_cny", mode="before")
    @classmethod
    def exact_estimate(cls, value: object) -> object:
        return None if value is None else ModelBillingEntry.exact_money(value)

    @model_validator(mode="after")
    def knowledge(self) -> Self:
        for name in (
            "task_id",
            "call_id",
            "operation_id",
            "reservation_id",
            "observation_evidence_id",
            "collector_principal_id",
        ):
            non_nil_uuid(getattr(self, name), name)
        if self.status == "estimated":
            if (
                self.estimated_amount_cny is None
                or self.quote_pin is None
                or self.preparation_checksum is None
                or self.usage.input_tokens is None
                or self.usage.output_tokens is None
                or self.reason_code != "usage.estimated_from_pinned_quote"
            ):
                raise ValueError("known estimate requires actual totals and its pinned quote")
        elif (
            self.estimated_amount_cny is not None
            or self.reason_code == "usage.estimated_from_pinned_quote"
        ):
            raise ValueError("unknown usage estimate cannot claim an amount")
        if self.quote_pin is not None and self.quote_pin.target != self.target:
            raise ValueError("usage estimate quote differs from its original sent target")
        return self

    def evidence_id(self) -> UUID:
        return uuid5(USAGE_NAMESPACE, str(self.observation_evidence_id))
