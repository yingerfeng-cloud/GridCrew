"""Only synthetic in-memory settings; this module never loads .env.m3 or account credentials."""

from dataclasses import FrozenInstanceError
from uuid import UUID, uuid4

import pytest
from gridcrew_config.model_gateway import ModelGatewaySettings
from gridcrew_config.model_targets import ModelTargetInventory
from pydantic import SecretStr


def configured() -> ModelGatewaySettings:
    return ModelGatewaySettings(
        paid_calls_authorized=True,
        egress_mode="synthetic_non_sensitive",
        calls_enabled=False,
        bailian_api_key=SecretStr("software-primary-credential"),
        ark_api_key=SecretStr("software-backup-credential"),
        bailian_price_version="bailian-cn-flash-reference-20261012-v1",
        ark_price_version="ark-cn-lite-standard-reference-20261012-v1",
    )


def test_inventory_exposes_only_references_without_reading_secret_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = configured()

    def forbidden(*_: object) -> str:
        raise AssertionError("inventory must not read a key value")

    monkeypatch.setattr(SecretStr, "get_secret_value", forbidden)
    inventory = ModelTargetInventory(settings, tenant_id=uuid4())
    assert inventory.authorized_configuration and not inventory.calls_enabled
    for key in ("bailian.cn.flash.20260715", "ark.cn.lite.260915"):
        descriptor = inventory.descriptor_data(key)
        assert str(descriptor["credential_ref"]).startswith("env:GRIDCREW_M3_")
        assert "api_key" not in descriptor and "software-primary-credential" not in repr(inventory)


def test_each_immutable_inventory_requires_new_bound_admission_evidence() -> None:
    settings, tenant = configured(), uuid4()
    first, second = (
        ModelTargetInventory(settings, tenant_id=tenant),
        ModelTargetInventory(settings, tenant_id=tenant),
    )
    assert first.binding_id != second.binding_id
    with pytest.raises(FrozenInstanceError):
        first.tenant_id = uuid4()  # type: ignore[misc]
    with pytest.raises(ValueError):
        ModelTargetInventory(settings, tenant_id=UUID(int=0))


@pytest.mark.parametrize("key", ["unknown.vendor", "bailian.cn.plus", "ark.cn.pro"])
def test_unapproved_aliases_cannot_resolve_to_credentials(key: str) -> None:
    inventory = ModelTargetInventory(configured(), tenant_id=uuid4())
    with pytest.raises(ValueError):
        inventory.descriptor_data(key)


@pytest.mark.parametrize("mode", ["disabled", "tenant", "snapshot", "alias"])
def test_credential_resolution_requires_enabled_exact_tenant_snapshot(mode: str) -> None:
    settings = configured().model_copy(update={"calls_enabled": mode != "disabled"})
    inventory = ModelTargetInventory(settings, tenant_id=uuid4())
    with pytest.raises(ValueError):
        inventory.resolve_credential(
            uuid4() if mode == "tenant" else inventory.tenant_id,
            "unknown.vendor" if mode == "alias" else "bailian.cn.flash.20260715",
            uuid4() if mode == "snapshot" else inventory.binding_id,
        )


@pytest.mark.parametrize("primary", [True, False])
def test_enabled_snapshot_returns_only_its_corresponding_secret_wrapper(primary: bool) -> None:
    settings = configured().model_copy(update={"calls_enabled": True})
    inventory = ModelTargetInventory(settings, tenant_id=uuid4())
    value = inventory.resolve_credential(
        inventory.tenant_id,
        "bailian.cn.flash.20260715" if primary else "ark.cn.lite.260915",
        inventory.binding_id,
    )
    assert value is (settings.bailian_api_key if primary else settings.ark_api_key)
    assert "software-primary-credential" not in repr(value)
