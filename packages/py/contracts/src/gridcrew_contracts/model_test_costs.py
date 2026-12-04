"""Test budget calculations never claim a confirmed account charge."""

from typing import Annotated, Literal, Self
from uuid import UUID, uuid5

from pydantic import AwareDatetime, Field, field_validator, model_validator

from gridcrew_contracts.assembly import AssetScopeContract, Checksum, FrozenContract, non_nil_uuid
from gridcrew_contracts.model_charges import CnyCharge, ModelBillingEntry

TEST_COST_KIND = "model_test_cost_v1"
TEST_COST_SOURCE = "gridcrew.model.test-cost.v1"
TEST_COST_VERSION = "gridcrew-model-test-cost-v1"
_NAMESPACE = UUID("83ec789c-6e60-50db-b7b4-fb79c0e8691a")


class TestCostUsageReference(FrozenContract):
    attempt: Annotated[int, Field(strict=True, ge=1, le=6)]
    evidence_id: UUID
    checksum: Checksum


class ModelTestCostDocument(FrozenContract):
    profile: Literal["gridcrew.model.test-cost.v1"] = "gridcrew.model.test-cost.v1"
    scope: AssetScopeContract
    task_id: UUID
    call_id: UUID
    operation_id: UUID
    reservation_id: UUID
    request_hash: Checksum
    closed_run_id: Annotated[str, Field(min_length=1, max_length=255)]
    closed_run_generation: Annotated[int, Field(strict=True, ge=1)]
    closed_at: AwareDatetime
    usage_sources: Annotated[tuple[TestCostUsageReference, ...], Field(min_length=1, max_length=6)]
    currency: Literal["CNY"] = "CNY"
    basis: Literal["observed_totals_times_pinned_public_reference"] = (
        "observed_totals_times_pinned_public_reference"
    )
    calculated_amount_cny: CnyCharge
    actual_cost_status: Literal["unknown"] = "unknown"
    actual_amount_cny: None = None
    collector_principal_id: UUID

    @field_validator("calculated_amount_cny", mode="before")
    @classmethod
    def exact_amount(cls, value: object) -> object:
        return ModelBillingEntry.exact_money(value)

    @model_validator(mode="after")
    def identities(self) -> Self:
        for name in (
            "task_id",
            "call_id",
            "operation_id",
            "reservation_id",
            "collector_principal_id",
        ):
            non_nil_uuid(getattr(self, name), name)
        if tuple(s.attempt for s in self.usage_sources) != tuple(
            sorted({s.attempt for s in self.usage_sources})
        ) or len({s.evidence_id for s in self.usage_sources}) != len(self.usage_sources):
            raise ValueError("Test cost requires each original sent attempt exactly once")
        return self

    def evidence_id(self) -> UUID:
        return uuid5(_NAMESPACE, f"{self.scope.tenant_id}:{self.reservation_id}")
