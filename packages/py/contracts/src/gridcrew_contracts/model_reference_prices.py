"""Public price bindings for test calculations; never account quotes or billed charges."""

from decimal import Decimal
from typing import Final, Literal, Self

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract, PositiveInteger
from gridcrew_contracts.model_targets import ModelTargetDescriptor, Rate

REFERENCE_PRICE_SNAPSHOT: Final = "6e75d7741c13bd26ad90ebc31f47eba79c109289bcf31ec0543a331c6fdd3c2d"
QWEN38_REFERENCE_PRICE_SNAPSHOT: Final = (
    "a1586008f95674e243e7cf8ff6981fd6dbe18167d73f6755c7aa58db1927f26c"
)

OPENAI_REFERENCE_PRICE_SNAPSHOT: Final = (
    "e05fc690e7c3ab028871086d839b5b84e22161cc3c4d6ac410587c8209b468a6"
)
OPENAI_PAIR_REFERENCE_PRICE_SNAPSHOT: Final = (
    "ac89efc9a32af79a075556cf56c34608a0706396636853706ba463cf7d7c1063"
)
OPENAI_TERRA_NONE_REFERENCE_PRICE_SNAPSHOT: Final = (
    "5671217ff7d765cbba2fa49542502e7e0ea6eb9fb588676803174ce6f9b6ea8b"
)


class ModelBudgetConversion(FrozenContract):
    """Dated engineering budget assumption, never a provider CNY quote or official FX rate."""

    source_currency: Literal["USD"] = "USD"
    source_input_per_million: Literal["1.00", "0.10", "2.00"] = "1.00"
    source_output_per_million: Literal["5.00", "0.50", "10.00"] = "5.00"
    budget_cny_per_usd: Literal["8.00"] = "8.00"
    checked_on: Literal["2026-10-29", "2026-11-06", "2026-11-09"] = "2026-10-29"
    basis: Literal["fixed_test_budget_assumption_not_official_fx_or_cny_price"] = (
        "fixed_test_budget_assumption_not_official_fx_or_cny_price"
    )
    cache_writes: Literal["disabled_explicit_mode_without_breakpoints"] = (
        "disabled_explicit_mode_without_breakpoints"
    )


def reference_snapshot_for_target(target: ModelTargetDescriptor) -> str:
    if target.target_key == "openai.global.terra61.none.v1":
        return OPENAI_TERRA_NONE_REFERENCE_PRICE_SNAPSHOT
    if target.target_key in {"openai.global.luna6.v1", "openai.global.sol61.v1"}:
        return OPENAI_PAIR_REFERENCE_PRICE_SNAPSHOT
    if target.target_key == "openai.global.terra61.v1":
        return OPENAI_REFERENCE_PRICE_SNAPSHOT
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
        "e05fc690e7c3ab028871086d839b5b84e22161cc3c4d6ac410587c8209b468a6",
        "ac89efc9a32af79a075556cf56c34608a0706396636853706ba463cf7d7c1063",
        "5671217ff7d765cbba2fa49542502e7e0ea6eb9fb588676803174ce6f9b6ea8b",
    ] = REFERENCE_PRICE_SNAPSHOT
    snapshot_checked_on: Literal[
        "2026-10-12", "2026-10-25", "2026-10-29", "2026-11-06", "2026-11-09"
    ] = "2026-10-12"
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

    budget_conversion: ModelBudgetConversion | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def binding_window(self) -> Self:
        expected_date = {
            "bailian.cn.qwen38flash.v1": "2026-10-25",
            "openai.global.terra61.v1": "2026-10-29",
            "openai.global.terra61.none.v1": "2026-11-09",
            "openai.global.luna6.v1": "2026-11-06",
            "openai.global.sol61.v1": "2026-11-06",
        }.get(self.target.target_key, "2026-10-12")
        conversions = {
            "openai.global.terra61.v1": ("1.00", "5.00", "8", "40"),
            "openai.global.terra61.none.v1": ("1.00", "5.00", "8", "40"),
            "openai.global.luna6.v1": ("0.10", "0.50", "0.8", "4"),
            "openai.global.sol61.v1": ("2.00", "10.00", "16", "80"),
        }
        if self.target.target_key in conversions:
            input_usd, output_usd, input_cny, output_cny = conversions[self.target.target_key]
            if (
                self.budget_conversion is None
                or self.budget_conversion.source_input_per_million != input_usd
                or self.budget_conversion.source_output_per_million != output_usd
                or self.budget_conversion.checked_on != expected_date
                or self.input_cny_per_million != Decimal(input_cny)
                or self.output_cny_per_million != Decimal(output_cny)
            ):
                raise ValueError("OpenAI test budget needs the fixed USD conversion assumption")
        elif self.budget_conversion is not None:
            raise ValueError("legacy reference cannot acquire a different currency conversion")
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
