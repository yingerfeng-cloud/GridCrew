"""Public price bindings for test calculations; never account quotes or billed charges."""

from typing import Final, Literal, Self

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract, PositiveInteger
from gridcrew_contracts.model_targets import ModelTargetDescriptor, Rate

REFERENCE_PRICE_SNAPSHOT: Final = "6e75d7741c13bd26ad90ebc31f47eba79c109289bcf31ec0543a331c6fdd3c2d"
QWEN38_REFERENCE_PRICE_SNAPSHOT: Final = (
    "a1586008f95674e243e7cf8ff6981fd6dbe18167d73f6755c7aa58db1927f26c"
)


def reference_snapshot_for_target(target: ModelTargetDescriptor) -> str:
    return (
        QWEN38_REFERENCE_PRICE_SNAPSHOT
        if target.target_key == "bailian.cn.qwen38flash.v1"
        else REFERENCE_PRICE_SNAPSHOT
    )


class ModelReferencePriceDocument(FrozenContract):
    profile: Literal["gridcrew.model.public-reference-price.v1"] = (
        "gridcrew.model.public-reference-price.v1"
    )
    target: ModelTargetDescriptor = Field(repr=False)
    access_evidence_checksum: Checksum
    snapshot_checksum: Literal[
        "6e75d7741c13bd26ad90ebc31f47eba79c109289bcf31ec0543a331c6fdd3c2d",
        "a1586008f95674e243e7cf8ff6981fd6dbe18167d73f6755c7aa58db1927f26c",
    ] = REFERENCE_PRICE_SNAPSHOT
    snapshot_checked_on: Literal["2026-10-12", "2026-10-25"] = "2026-10-12"
    status: Literal["public_reference_only"] = "public_reference_only"
    bound_at: AwareDatetime
    expires_at: AwareDatetime
    currency: Literal["CNY"] = "CNY"
    unit: Literal["per_1000000_tokens"] = "per_1000000_tokens"
    inference_tier: Literal["standard_online"] = "standard_online"
    input_tokens_upper_inclusive: PositiveInteger
    input_cny_per_million: Rate
    output_cny_per_million: Rate
    source_url: str = Field(min_length=1, max_length=2048)
    model_source_url: str = Field(min_length=1, max_length=2048)
    source_method: Literal[
        "readable_official_document", "official_search_index_with_complete_table_header"
    ]
    account_price_verified: Literal[False] = False
    account_billing_verified: Literal[False] = False
    cache_discount_assumed: Literal[False] = False
    free_credit_assumed: Literal[False] = False
    batch_discount_assumed: Literal[False] = False

    @model_validator(mode="after")
    def binding_window(self) -> Self:
        expected_date = (
            "2026-10-25" if self.target.target_key == "bailian.cn.qwen38flash.v1" else "2026-10-12"
        )
        if (
            self.snapshot_checksum != reference_snapshot_for_target(self.target)
            or self.snapshot_checked_on != expected_date
        ):
            raise ValueError("reference snapshot differs from the fixed model version")
        if (
            self.bound_at >= self.expires_at
            or self.bound_at.date().isoformat() < self.snapshot_checked_on
        ):
            raise ValueError("reference binding requires a valid window after its dated snapshot")
        return self
