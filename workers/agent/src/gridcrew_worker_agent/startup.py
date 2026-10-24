"""Explicit M3 Agent assets, including a new immutable credential snapshot per load."""

from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from gridcrew_application.evaluation_input_rechecks import HistoricalChatCounters
from gridcrew_config import Settings
from gridcrew_config.model_gateway import load_model_gateway_settings
from gridcrew_config.model_targets import ModelTargetInventory
from gridcrew_config.worker_runtime import WorkerRuntimeConfigurationError
from gridcrew_persistence.worker_runtime import (
    load_worker_runtime_assets,
    resolve_runtime_collectors,
)
from gridcrew_tool_gateway.connector_target_configuration import load_connector_targets

from gridcrew_worker_agent.factory import CognitiveBindings


@dataclass(frozen=True, slots=True, repr=False)
class AgentStartupBindings:
    cognition: CognitiveBindings
    historical_counters: HistoricalChatCounters


async def load_agent_bindings(settings: Settings) -> AgentStartupBindings:
    assets = load_worker_runtime_assets(settings, "agent")
    targets = load_connector_targets(settings.connector_target_manifest_path)
    collectors = await resolve_runtime_collectors(settings, assets)
    inventory = _model_inventory(assets.manifest.model_env_file, assets.manifest.tenant_id)
    return AgentStartupBindings(
        CognitiveBindings(
            collectors["model"],
            inventory,
            assets.counters.current,
            None,
            targets,
            historical_counters=assets.counters.historical,
        ),
        assets.counters.historical,
    )


def _model_inventory(path: Path | None, tenant: UUID) -> ModelTargetInventory:
    # Only this role reads the explicitly selected model environment. No default
    # .env.m3, no SDK credential lookup, no call switch changes or account proof.
    try:
        configured = load_model_gateway_settings(path)
        inventory = ModelTargetInventory(configured, tenant)
        if not inventory.authorized_configuration:
            raise ValueError("Incomplete model configuration")
        for target in ("bailian.cn.flash.20260715", "ark.cn.lite.260915"):
            inventory.descriptor_data(target)
    except (OSError, ValueError):
        raise WorkerRuntimeConfigurationError(
            "M3 Agent model configuration is unavailable"
        ) from None
    return inventory
