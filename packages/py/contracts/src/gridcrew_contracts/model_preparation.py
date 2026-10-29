"""Private preparation facts. Quote/counter references are not execution or billing approval."""

from decimal import Decimal
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract, LogicalKey, non_nil_uuid
from gridcrew_contracts.model_targets import ModelTargetDescriptor


class ModelTargetQuotePin(FrozenContract):
    target: ModelTargetDescriptor = Field(repr=False)
    access_evidence_id: UUID
    access_evidence_checksum: Checksum
    price_evidence_id: UUID
    price_evidence_checksum: Checksum

    @model_validator(mode="after")
    def non_nil(self) -> Self:
        non_nil_uuid(self.access_evidence_id, "access_evidence_id")
        non_nil_uuid(self.price_evidence_id, "price_evidence_id")
        return self


class ModelPreparationDocument(FrozenContract):
    profile: Literal["gridcrew.model.preparation.v1"] = "gridcrew.model.preparation.v1"
    tenant_id: UUID
    task_id: UUID
    operation_id: UUID
    request_hash: Checksum
    reservation_id: UUID
    amount_cny: Annotated[
        Decimal, Field(gt=0, le=1, allow_inf_nan=False, max_digits=9, decimal_places=8)
    ]
    quote_pins: tuple[ModelTargetQuotePin, ...] = Field(min_length=2, max_length=2)
    messages_checksum: Checksum
    # Counter profile+configuration and full serialized count SHA, without private target metadata.
    counter_profiles: tuple[LogicalKey, ...] = Field(min_length=2, max_length=2)
    count_checksums: tuple[Checksum, ...] = Field(min_length=2, max_length=2)

    @model_validator(mode="after")
    def identities(self) -> Self:
        for name in ("tenant_id", "task_id", "operation_id", "reservation_id"):
            non_nil_uuid(getattr(self, name), name)
        if {p.target.target_key for p in self.quote_pins} != {
            "bailian.cn.flash.20260715",
            "ark.cn.lite.260915",
        }:
            raise ValueError("preparation must bind both exact targets")
        return self


class EstimatedModelPreparationDocument(FrozenContract):
    """Same reservation and quote pins; estimates cannot occupy count proof fields."""

    profile: Literal["gridcrew.model.preparation.v2"] = "gridcrew.model.preparation.v2"
    tenant_id: UUID
    task_id: UUID
    operation_id: UUID
    request_hash: Checksum
    reservation_id: UUID
    amount_cny: Annotated[
        Decimal, Field(gt=0, le=1, allow_inf_nan=False, max_digits=9, decimal_places=8)
    ]
    quote_pins: tuple[ModelTargetQuotePin, ...] = Field(min_length=2, max_length=2)
    messages_checksum: Checksum
    estimate_profiles: tuple[Literal["gridcrew.model.visible-utf8-estimate.v1"], ...] = Field(
        min_length=2, max_length=2
    )
    estimate_checksums: tuple[Checksum, ...] = Field(min_length=2, max_length=2)

    @model_validator(mode="after")
    def identities(self) -> Self:
        for name in ("tenant_id", "task_id", "operation_id", "reservation_id"):
            non_nil_uuid(getattr(self, name), name)
        keys = {p.target.target_key for p in self.quote_pins}
        if keys not in (
            {"bailian.cn.flash.20260715", "ark.cn.lite.260915"},
            {"bailian.cn.qwen38flash.v1", "ark.cn.lite.260915"},
            {"openai.global.terra61.v1", "ark.cn.lite.260915"},
        ):
            raise ValueError("preparation must bind both exact targets")
        return self


type ModelPreparationFacts = ModelPreparationDocument | EstimatedModelPreparationDocument


def read_model_preparation(
    value: object, *, estimated_inputs_enabled: bool = False
) -> ModelPreparationFacts:
    """Read v1 unchanged; an explicit selection is required to read v2 funding facts."""
    if isinstance(value, dict) and value.get("profile") == "gridcrew.model.preparation.v2":
        if estimated_inputs_enabled is not True:
            raise ValueError("Estimated model preparation is disabled")
        return EstimatedModelPreparationDocument.model_validate(value)
    return ModelPreparationDocument.model_validate(value)
