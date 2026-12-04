"""Server evidence documents for account access and confirmed quotes, never actual billing."""

from decimal import Decimal
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import (
    Checksum,
    FrozenContract,
    LogicalKey,
    PositiveInteger,
    non_nil_uuid,
)

PrimaryTargetKey = Literal[
    "bailian.cn.flash.20260715",
    "bailian.cn.qwen38flash.v1",
    "openai.global.terra61.v1",
    "openai.global.terra61.none.v1",
    "openai.global.luna6.v1",
    "openai.global.sol61.v1",
]
TargetKey = Literal[
    "bailian.cn.flash.20260715",
    "bailian.cn.qwen38flash.v1",
    "ark.cn.lite.260915",
    "openai.global.terra61.v1",
    "openai.global.terra61.none.v1",
    "openai.global.luna6.v1",
    "openai.global.sol61.v1",
]
CredentialReference = Literal[
    "env:GRIDCREW_M3_BAILIAN_API_KEY", "env:GRIDCREW_M3_ARK_API_KEY", "env:OPENAI_API_KEY"
]
Rate = Annotated[Decimal, Field(gt=0, allow_inf_nan=False, max_digits=18, decimal_places=8)]


class ModelTargetDescriptor(FrozenContract):
    target_key: TargetKey
    provider_profile: Literal["bailian_cn_chat_v1", "ark_cn_chat_v3", "openai_global_chat_v1"]
    model: Annotated[str, Field(min_length=1, max_length=256)]
    base_url: Annotated[str, Field(min_length=1, max_length=2048)]
    price_version: LogicalKey
    credential_ref: CredentialReference
    credential_binding_id: UUID
    region: Literal["cn-beijing", "global"] = "cn-beijing"
    interface: Literal["chat_completions"] = "chat_completions"
    thinking: Literal["disabled", "low", "none"] = "disabled"
    modality: Literal["text"] = "text"

    @model_validator(mode="after")
    def identity(self) -> Self:
        non_nil_uuid(self.credential_binding_id, "credential_binding_id")
        return self


class ModelAccountAccessDocument(FrozenContract):
    profile: Literal["gridcrew.model.account-access.v1"]
    target: ModelTargetDescriptor
    observed_at: AwareDatetime
    expires_at: AwareDatetime
    provider_request_id: Annotated[str, Field(min_length=1, max_length=256)]

    @model_validator(mode="after")
    def validity(self) -> Self:
        if self.observed_at >= self.expires_at:
            raise ValueError("access evidence needs a positive validity window")
        return self


class ModelAccountPriceDocument(FrozenContract):
    profile: Literal["gridcrew.model.account-price.v1"]
    target: ModelTargetDescriptor
    access_evidence_checksum: Checksum
    observed_at: AwareDatetime
    expires_at: AwareDatetime
    quote_id: Annotated[str, Field(min_length=1, max_length=256)]
    billing_model: Annotated[str, Field(min_length=1, max_length=256)]
    status: Literal["account_quote_confirmed"]
    currency: Literal["CNY"]
    unit: Literal["per_1000000_tokens"]
    input_tokens_lower_exclusive: Literal[0]
    input_tokens_upper_inclusive: PositiveInteger
    input_cny_per_million: Rate
    output_cny_per_million: Rate
    cache_discount_assumed: Literal[False]
    free_credit_assumed: Literal[False]
    batch_discount_assumed: Literal[False]

    @model_validator(mode="after")
    def validity(self) -> Self:
        if self.observed_at >= self.expires_at:
            raise ValueError("price evidence needs a positive validity window")
        return self
