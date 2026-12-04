"""Explicit M3 model configuration; no network calls or budget ledger."""

from __future__ import annotations

import os
import re
import stat
from collections.abc import Mapping
from decimal import Decimal
from io import StringIO
from pathlib import Path
from typing import Any, Final, Literal, Self

from dotenv import dotenv_values
from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BAILIAN_CREDENTIAL_REF = "env:GRIDCREW_M3_BAILIAN_API_KEY"
ARK_CREDENTIAL_REF = "env:GRIDCREW_M3_ARK_API_KEY"
OPENAI_CREDENTIAL_REF = "env:OPENAI_API_KEY"
OPENAI_BASE_URL: Final = "https://api.openai.com/v1"
OPENAI_TARGET_KEY: Final = "openai.global.terra61.v1"
OPENAI_PRICE_VERSION: Final = "openai-terra61-usd-budget-20261029-v1"
OPENAI_TERRA_NONE_TARGET_KEY: Final = "openai.global.terra61.none.v1"
OPENAI_TERRA_NONE_PRICE_VERSION: Final = "openai-terra61-none-usd-budget-20261110-v1"
OPENAI_MODELS: Final = {
    OPENAI_TARGET_KEY: "gpt-6.1-terra",
    "openai.global.luna6.v1": "gpt-6-luna",
    "openai.global.sol61.v1": "gpt-6.1-sol",
    OPENAI_TERRA_NONE_TARGET_KEY: "gpt-6.1-terra",
}
OPENAI_PRICES: Final = {
    "gpt-6.1-terra": OPENAI_PRICE_VERSION,
    "gpt-6-luna": "openai-luna6-usd-budget-20261106-v1",
    "gpt-6.1-sol": "openai-sol61-usd-budget-20261106-v1",
}
BAILIAN_BEIJING_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
ARK_BEIJING_URL = "https://ark.cn-beijing.volces.com/api/v3"
BAILIAN_MODELS = {
    "bailian.cn.flash.20260715": "qwen3.7-flash-2026-07-15",
    "bailian.cn.qwen38flash.v1": "qwen3.8-flash",
}
MAX_MODEL_ENV_BYTES = 32768
PROVIDERS = frozenset({"bailian", "ark", "openai"})


class ModelGatewaySettings(BaseSettings):
    """M3 admission settings, separate from existing service/identity settings.

    Authorized maxima constrain configuration. Actual concurrent reservations,
    usage settlement and egress checks belong to the S3 Gateway implementation.
    """

    model_config = SettingsConfigDict(
        env_prefix="GRIDCREW_M3_",
        case_sensitive=False,
        extra="forbid",
        validate_default=True,
        hide_input_in_errors=True,
        frozen=True,
        populate_by_name=True,
    )

    paid_calls_authorized: bool = False
    egress_mode: Literal["deny", "synthetic_non_sensitive"] = "deny"
    calls_enabled: bool = False
    currency: Literal["CNY"] = "CNY"
    total_budget: Decimal = Field(default=Decimal("500"), gt=0, le=500)
    daily_budget: Decimal = Field(default=Decimal("100"), gt=0, le=100)
    round_budget: Decimal = Field(default=Decimal("30"), gt=0, le=30)
    task_budget: Decimal = Field(default=Decimal("1"), gt=0, le=1)
    primary_provider: Literal["bailian", "openai"] = "bailian"
    fallback_provider: Literal["ark", "openai"] = "ark"
    openai_base_url: Literal["https://api.openai.com/v1"] = OPENAI_BASE_URL
    openai_model: Literal["gpt-6.1-terra", "gpt-6-luna", "gpt-6.1-sol"] = "gpt-6.1-terra"
    openai_fallback_model: Literal["gpt-6.1-terra", "gpt-6-luna", "gpt-6.1-sol"] = "gpt-6.1-terra"
    # A new target identity preserves the original Terra-low descriptors and history.
    openai_terra_reasoning_effort: Literal["low", "none"] = "low"
    # Opt-in to the observed OS-owned HTTP loopback proxy. Never discover or trust ambient proxies.
    openai_proxy_url: Literal["http://127.0.0.1:15236"] | None = None
    openai_api_key: SecretStr | None = Field(
        default=None, repr=False, exclude=True, validation_alias="OPENAI_API_KEY"
    )
    openai_price_version: (
        Literal[
            "openai-terra61-usd-budget-20261029-v1",
            "openai-luna6-usd-budget-20261106-v1",
            "openai-sol61-usd-budget-20261106-v1",
            "openai-terra61-none-usd-budget-20261110-v1",
        ]
        | None
    ) = None
    openai_fallback_price_version: (
        Literal[
            "openai-terra61-usd-budget-20261029-v1",
            "openai-luna6-usd-budget-20261106-v1",
            "openai-sol61-usd-budget-20261106-v1",
            "openai-terra61-none-usd-budget-20261110-v1",
        ]
        | None
    ) = None
    bailian_base_url: str = BAILIAN_BEIJING_URL
    bailian_model: str = Field(default="qwen3.7-flash-2026-07-15", min_length=1, max_length=256)
    bailian_api_key: SecretStr | None = Field(default=None, repr=False, exclude=True)
    bailian_price_version: str | None = Field(default=None, min_length=1, max_length=128)
    ark_base_url: str = ARK_BEIJING_URL
    ark_model: str = Field(default="doubao-seed-2-1-lite-260915", min_length=1, max_length=256)
    ark_api_key: SecretStr | None = Field(default=None, repr=False, exclude=True)
    ark_price_version: str | None = Field(default=None, min_length=1, max_length=128)

    @field_validator("bailian_base_url")
    @classmethod
    def restrict_bailian_endpoint(cls, value: str) -> str:
        if value != BAILIAN_BEIJING_URL and not re.fullmatch(
            r"https://[a-zA-Z0-9-]+\.cn-beijing\.maas\.aliyuncs\.com/compatible-mode/v1",
            value,
        ):
            raise ValueError("only the configured Beijing Bailian endpoint is allowed")
        return value

    @field_validator("ark_base_url")
    @classmethod
    def restrict_ark_endpoint(cls, value: str) -> str:
        if value != ARK_BEIJING_URL:
            raise ValueError("only the Beijing Ark endpoint is allowed")
        return value

    @field_validator("bailian_api_key", "ark_api_key", "openai_api_key", mode="before")
    @classmethod
    def reject_placeholder_credentials(cls, value: object) -> object:
        raw = value.get_secret_value() if isinstance(value, SecretStr) else value
        if raw is None or raw == "":
            return None
        if isinstance(raw, str) and (
            raw != raw.strip() or raw.lower() in {"change-me", "sk-xxx", "your-api-key"}
        ):
            raise ValueError("model credentials must be non-placeholder values without whitespace")
        return value

    @field_validator("bailian_price_version", "ark_price_version", mode="before")
    @classmethod
    def empty_price_is_unknown(cls, value: object) -> object:
        return None if value == "" else value

    @field_validator("bailian_model", "ark_model", "bailian_price_version", "ark_price_version")
    @classmethod
    def restrict_identifiers(cls, value: str | None) -> str | None:
        if value is not None and not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:-]*", value):
            raise ValueError("model and price identifiers must be bounded identifiers")
        return value

    @model_validator(mode="after")
    def enforce_authorized_configuration(self) -> Self:
        if not self.task_budget <= self.round_budget <= self.daily_budget <= self.total_budget:
            raise ValueError("budget caps must be ordered task <= round <= daily <= total")
        terra_none = self.openai_terra_reasoning_effort == "none"
        if terra_none and not (
            self.primary_provider == "openai"
            and (
                self.openai_model == "gpt-6.1-terra"
                or (
                    self.fallback_provider == "openai"
                    and self.openai_fallback_model == "gpt-6.1-terra"
                )
            )
        ):
            raise ValueError("Terra reasoning mode requires a selected OpenAI Terra target")
        primary_price = (
            OPENAI_TERRA_NONE_PRICE_VERSION
            if terra_none and self.openai_model == "gpt-6.1-terra"
            else OPENAI_PRICES[self.openai_model]
        )
        if self.openai_price_version is not None and self.openai_price_version != primary_price:
            raise ValueError("OpenAI model and fixed reference price must match")
        if self.fallback_provider == "openai":
            if self.primary_provider != "openai" or (
                self.openai_model,
                self.openai_fallback_model,
            ) not in {
                ("gpt-6-luna", "gpt-6.1-sol"),
                ("gpt-6.1-sol", "gpt-6-luna"),
                ("gpt-6-luna", "gpt-6.1-terra"),
                ("gpt-6.1-terra", "gpt-6-luna"),
            }:
                raise ValueError("all-OpenAI routing requires two different OpenAI models")
            if (
                self.openai_fallback_price_version is not None
                and self.openai_fallback_price_version
                != (
                    OPENAI_TERRA_NONE_PRICE_VERSION
                    if terra_none and self.openai_fallback_model == "gpt-6.1-terra"
                    else OPENAI_PRICES[self.openai_fallback_model]
                )
            ):
                raise ValueError("OpenAI fallback model and fixed reference price must match")
        if self.calls_enabled and self.configuration_gaps:
            raise ValueError(
                "model calls cannot be enabled before authorized configuration is ready"
            )
        return self

    @property
    def configuration_gaps(self) -> tuple[str, ...]:
        gaps: list[str] = []
        if not self.paid_calls_authorized:
            gaps.append("paid_call_authorization")
        if self.egress_mode != "synthetic_non_sensitive":
            gaps.append("synthetic_egress_authorization")
        if self.primary_provider == "openai":
            if self.openai_api_key is None:
                gaps.append("openai_api_key")
            if self.openai_price_version is None:
                gaps.append("openai_price_version")
        elif self.bailian_api_key is None:
            gaps.append("bailian_api_key")
        if self.fallback_provider == "ark" and self.ark_api_key is None:
            gaps.append("ark_api_key")
        if self.primary_provider == "bailian" and self.bailian_price_version is None:
            gaps.append("bailian_price_version")
        if self.fallback_provider == "ark" and self.ark_price_version is None:
            gaps.append("ark_price_version")
        if self.fallback_provider == "openai" and self.openai_fallback_price_version is None:
            gaps.append("openai_fallback_price_version")
        return tuple(gaps)

    def safe_status(self) -> dict[str, object]:
        """Readiness is configuration only, never a live-model or ledger result."""

        return {
            "settings_valid": True,
            "configuration_ready": not self.configuration_gaps,
            "configuration_gaps": self.configuration_gaps,
            "calls_enabled": self.calls_enabled,
            "paid_calls_authorized": self.paid_calls_authorized,
            "egress_mode": self.egress_mode,
            "currency": self.currency,
            "budgets": {
                "total": str(self.total_budget),
                "daily": str(self.daily_budget),
                "round": str(self.round_budget),
                "task": str(self.task_budget),
            },
            "primary": {
                "base_url": self.openai_base_url,
                "model": self.openai_model,
                "credential_ref": OPENAI_CREDENTIAL_REF,
                "proxy_url": self.openai_proxy_url,
                "credential_present": self.openai_api_key is not None,
                "price_version": self.openai_price_version,
            }
            if self.primary_provider == "openai"
            else {
                "base_url": self.bailian_base_url,
                "model": self.bailian_model,
                "credential_ref": BAILIAN_CREDENTIAL_REF,
                "credential_present": self.bailian_api_key is not None,
                "price_version": self.bailian_price_version,
            },
            "fallback": {
                "base_url": self.openai_base_url,
                "model": self.openai_fallback_model,
                "credential_ref": OPENAI_CREDENTIAL_REF,
                "proxy_url": self.openai_proxy_url,
                "credential_present": self.openai_api_key is not None,
                "price_version": self.openai_fallback_price_version,
            }
            if self.fallback_provider == "openai"
            else {
                "base_url": self.ark_base_url,
                "model": self.ark_model,
                "credential_ref": ARK_CREDENTIAL_REF,
                "credential_present": self.ark_api_key is not None,
                "price_version": self.ark_price_version,
            },
            "live_model_verified": False,
            "runtime_budget_ledger_verified": False,
        }


def _read_model_environment(env_file: Path) -> str:
    # Opening a FIFO must not block the event loop before its type can be checked.
    descriptor = os.open(env_file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        before = os.fstat(descriptor)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_mode & 0o077
            or before.st_uid != os.getuid()
            or before.st_size > MAX_MODEL_ENV_BYTES
        ):
            raise ValueError("model environment file must be a small owner-only regular file")
        raw = os.read(descriptor, MAX_MODEL_ENV_BYTES + 1)
        after = os.fstat(descriptor)
        if (
            len(raw) > MAX_MODEL_ENV_BYTES
            or len(raw) != before.st_size
            or any(
                getattr(before, field) != getattr(after, field)
                for field in (
                    "st_dev",
                    "st_ino",
                    "st_uid",
                    "st_mode",
                    "st_nlink",
                    "st_size",
                    "st_mtime_ns",
                    "st_ctime_ns",
                )
            )
        ):
            raise ValueError("model environment file changed or exceeded its byte bound")
        return raw.decode("utf-8")
    finally:
        os.close(descriptor)


def deployment_model_settings(
    configured: Mapping[str, Any], file_values: Mapping[str, str | None]
) -> ModelGatewaySettings:
    """Ordinary and diagnostic workers honor the same deployment provider restrictions."""
    allowed = PROVIDERS
    policy = "GRIDCREW_M3_ALLOWED_PROVIDERS"
    for source in (file_values, os.environ):
        if policy in source:
            selected = {name.strip() for name in (source[policy] or "").split(",")}
            if not selected <= PROVIDERS:
                raise ValueError("Unknown provider in the M3 deployment allowlist")
            allowed = allowed.intersection(selected)
    disabled_keys = {provider + "_api_key": None for provider in PROVIDERS - allowed}
    settings = ModelGatewaySettings(**{**configured, **disabled_keys})
    if {settings.primary_provider, settings.fallback_provider} - allowed:
        raise ValueError("Model route includes a provider disabled in this M3 deployment")
    return settings


def load_model_gateway_settings(env_file: Path | None = None) -> ModelGatewaySettings:
    """Load an explicit deployment. Process overrides can only narrow its provider scope.

    With no path this is environment-only. Do not implicitly load service .env,
    personal credentials, SDK defaults or model developer-account credentials.
    """

    values: dict[str, str | None] = {}
    if env_file is not None:
        values = dict(
            dotenv_values(stream=StringIO(_read_model_environment(env_file)), interpolate=False)
        )
    configured: dict[str, str | None] = {}
    for name in ModelGatewaySettings.model_fields:
        if name == "openai_api_key":
            # This explicit, user-approved reference is process-only; never read it from a file.
            configured[name] = os.environ.get("OPENAI_API_KEY")
            continue
        variable = "GRIDCREW_M3_" + name.upper()
        if variable in os.environ:
            configured[name] = os.environ[variable]
        elif variable in values:
            configured[name] = values[variable]
    return deployment_model_settings(configured, values)
