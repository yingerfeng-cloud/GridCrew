"""Actual entry-point argument selection; connection, DB and telemetry are explicit ports."""

from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from gridcrew_config.model_gateway import ModelGatewaySettings
from gridcrew_config.model_targets import ModelTargetInventory
from gridcrew_observability import create_noop_observability
from gridcrew_worker_agent import main
from gridcrew_worker_agent.factory import CognitiveBindings
from pydantic import SecretStr
from temporalio.client import Client

from scripts.generate_openapi import generated_settings


@pytest.mark.parametrize("enabled", [False, True])
async def test_only_enabled_explicit_cognition_advertises_its_loaded_inventory(
    monkeypatch: pytest.MonkeyPatch, enabled: bool
) -> None:
    inventory = ModelTargetInventory(
        ModelGatewaySettings(
            paid_calls_authorized=True,
            egress_mode="synthetic_non_sensitive",
            calls_enabled=enabled,
            bailian_api_key=SecretStr("test-secret-bailian"),
            ark_api_key=SecretStr("test-secret-ark"),
            bailian_price_version="test.price.primary.v1",
            ark_price_version="test.price.fallback.v1",
        ),
        UUID("10000000-0000-4000-8000-000000000001"),
    )
    connect = AsyncMock(side_effect=RuntimeError("stop before actual connection"))
    monkeypatch.setattr(Client, "connect", connect)
    monkeypatch.setattr(main, "configure_observability", lambda _: create_noop_observability())
    settings = generated_settings().model_copy(update={"runtime_profile": "m3"})
    with pytest.raises(RuntimeError, match="stop before actual connection"):
        await main.run_worker(
            settings, bindings=cast(CognitiveBindings, SimpleNamespace(inventory=inventory))
        )
    identity = connect.call_args.kwargs["identity"]
    assert identity.startswith("gridcrew-m3-agent:")
    instance = UUID(hex=identity.removeprefix("gridcrew-m3-agent:"))
    assert (instance == inventory.binding_id) is enabled
