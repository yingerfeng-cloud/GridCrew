"""Tenant-bound, immutable target inventory; no secret reads, probes, prices or call enablement."""

from dataclasses import dataclass, field
from uuid import UUID, uuid4

from gridcrew_config.model_gateway import (
    ARK_CREDENTIAL_REF,
    BAILIAN_CREDENTIAL_REF,
    ModelGatewaySettings,
)


@dataclass(frozen=True, slots=True)
class ModelTargetInventory:
    _settings: ModelGatewaySettings = field(repr=False)
    tenant_id: UUID
    binding_id: UUID = field(init=False, default_factory=uuid4)

    def __post_init__(self) -> None:
        if self.tenant_id.int == 0:
            raise ValueError("target inventory needs an explicit tenant")
        # Each loaded credential snapshot needs new evidence, without hashing secret material.

    @property
    def authorized_configuration(self) -> bool:
        return not self._settings.configuration_gaps and self._settings.currency == "CNY"

    @property
    def calls_enabled(self) -> bool:
        return self._settings.calls_enabled

    def descriptor_data(self, target_key: str) -> dict[str, object]:
        s = self._settings
        if target_key == "bailian.cn.flash.20260715":
            if s.bailian_model != "qwen3.7-flash-2026-07-15" or s.bailian_api_key is None:
                raise ValueError("approved primary model or credential is unavailable")
            return {
                "target_key": target_key,
                "provider_profile": "bailian_cn_chat_v1",
                "model": s.bailian_model,
                "base_url": s.bailian_base_url,
                "price_version": s.bailian_price_version,
                "credential_ref": BAILIAN_CREDENTIAL_REF,
                "credential_binding_id": self.binding_id,
            }
        if target_key == "ark.cn.lite.260915":
            if s.ark_model != "doubao-seed-2-1-lite-260915" or s.ark_api_key is None:
                raise ValueError("approved fallback model or credential is unavailable")
            return {
                "target_key": target_key,
                "provider_profile": "ark_cn_chat_v3",
                "model": s.ark_model,
                "base_url": s.ark_base_url,
                "price_version": s.ark_price_version,
                "credential_ref": ARK_CREDENTIAL_REF,
                "credential_binding_id": self.binding_id,
            }
        raise ValueError("model target key is outside the approved pair")
