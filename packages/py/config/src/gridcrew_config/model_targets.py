"""Tenant-bound, immutable target inventory; no secret reads, probes, prices or call enablement."""

from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID, uuid4

from pydantic import SecretStr

from gridcrew_config.model_calibration import CalibrationSwitch
from gridcrew_config.model_gateway import (
    ARK_CREDENTIAL_REF,
    BAILIAN_CREDENTIAL_REF,
    BAILIAN_MODELS,
    OPENAI_CREDENTIAL_REF,
    OPENAI_MODELS,
    OPENAI_TERRA_NONE_TARGET_KEY,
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

    @property
    def openai_proxy_url(self) -> str | None:
        """Non-secret route of this exact loaded snapshot; legacy providers remain direct."""
        return (
            self._settings.openai_proxy_url if self._settings.primary_provider == "openai" else None
        )

    @property
    def primary_target_key(self) -> str:
        if self._settings.primary_provider == "openai":
            return self._openai_key(self._settings.openai_model)
        matches = [
            key for key, model in BAILIAN_MODELS.items() if model == self._settings.bailian_model
        ]
        if len(matches) != 1:
            raise ValueError("approved primary model is unavailable")
        return matches[0]

    @property
    def target_keys(self) -> tuple[str, str]:
        if self._settings.fallback_provider == "openai":
            fallback = self._openai_key(self._settings.openai_fallback_model)
            return self.primary_target_key, fallback
        return self.primary_target_key, "ark.cn.lite.260915"

    def _openai_key(self, selected_model: str) -> str:
        if (
            selected_model == "gpt-6.1-terra"
            and self._settings.openai_terra_reasoning_effort == "none"
        ):
            return OPENAI_TERRA_NONE_TARGET_KEY
        return next(key for key, model in OPENAI_MODELS.items() if model == selected_model)

    def resolve_credential(
        self, tenant_id: UUID, target_key: str, credential_binding_id: UUID
    ) -> SecretStr:
        """Private send-time access to this exact loaded snapshot; never load a file here."""
        if (
            tenant_id != self.tenant_id
            or credential_binding_id != self.binding_id
            or not self.authorized_configuration
            or not self.calls_enabled
        ):
            raise ValueError("enabled tenant-bound credential snapshot is required")
        self.descriptor_data(target_key)
        secret = (
            self._settings.openai_api_key
            if target_key in OPENAI_MODELS
            else self._settings.bailian_api_key
            if target_key in BAILIAN_MODELS
            else self._settings.ark_api_key
        )
        if secret is None:
            raise ValueError("configured target credential is unavailable")
        return secret

    def descriptor_data(self, target_key: str) -> dict[str, object]:
        s = self._settings
        if target_key not in self.target_keys:
            raise ValueError("model target key is outside the approved pair")
        if target_key in OPENAI_MODELS:
            if s.primary_provider != "openai" or s.openai_api_key is None:
                raise ValueError("approved OpenAI model or credential is unavailable")
            return {
                "target_key": target_key,
                "provider_profile": "openai_global_chat_v1",
                "model": OPENAI_MODELS[target_key],
                "base_url": s.openai_base_url,
                "price_version": s.openai_price_version
                if target_key == self.primary_target_key
                else s.openai_fallback_price_version,
                "credential_ref": OPENAI_CREDENTIAL_REF,
                "credential_binding_id": self.binding_id,
                "region": "global",
                "thinking": "none"
                if target_key in {"openai.global.luna6.v1", OPENAI_TERRA_NONE_TARGET_KEY}
                else "low",
            }
        if target_key in BAILIAN_MODELS:
            if s.bailian_model != BAILIAN_MODELS[target_key] or s.bailian_api_key is None:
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

    def resolve_calibration_credential(
        self,
        tenant_id: UUID,
        target_key: str,
        credential_binding_id: UUID,
        *,
        run_id: UUID,
        plan_checksum: str,
        created_at: datetime,
        expires_at: datetime,
        switch: CalibrationSwitch,
    ) -> SecretStr:
        """Approved diagnostic purpose over this real snapshot; normal enablement is unchanged."""
        switch.require(run_id, plan_checksum, created_at, expires_at)
        if (
            tenant_id != self.tenant_id
            or credential_binding_id != self.binding_id
            or not self.authorized_configuration
        ):
            raise ValueError("calibration.exact_credential_snapshot_required")
        self.descriptor_data(target_key)
        secret = (
            self._settings.openai_api_key
            if target_key in OPENAI_MODELS
            else self._settings.bailian_api_key
            if target_key in BAILIAN_MODELS
            else self._settings.ark_api_key
        )
        if secret is None:
            raise ValueError("calibration.bound_credential_unavailable")
        return secret
