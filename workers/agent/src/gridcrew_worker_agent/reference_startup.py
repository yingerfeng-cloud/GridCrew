"""Prepared role references; unregistered and default-disabled until ADR-014 is approved."""

from dataclasses import dataclass

from gridcrew_application.evaluation_input_rechecks import HistoricalChatCounters
from gridcrew_config import Settings
from gridcrew_config.model_gateway import ModelGatewaySettings
from gridcrew_config.model_targets import ModelTargetInventory
from gridcrew_persistence.worker_runtime import (
    load_reference_worker_runtime_assets,
    resolve_runtime_collectors,
)
from gridcrew_tool_gateway.connector_target_configuration import load_connector_targets

from gridcrew_worker_agent.reference_cognition import ReferenceCognitiveBindings
from gridcrew_worker_agent.startup import _model_inventory


@dataclass(frozen=True, slots=True, repr=False)
class ReferenceAgentStartupBindings:
    cognition: ReferenceCognitiveBindings
    historical_counters: HistoricalChatCounters


async def load_reference_agent_bindings(
    settings: Settings, *, enabled: bool = False, models_off: bool = False
) -> ReferenceAgentStartupBindings:
    assets = load_reference_worker_runtime_assets(settings, "agent", enabled=enabled)
    targets = load_connector_targets(settings.connector_target_manifest_path)
    collectors = await resolve_runtime_collectors(settings, assets)
    if models_off:
        # Supply all defaults so BaseSettings cannot enable egress or inherit a
        # credential from the operator's environment. Leave the model file unopened.
        offline = ModelGatewaySettings(
            **{
                name: field.get_default(call_default_factory=True)
                for name, field in ModelGatewaySettings.model_fields.items()
            }
        )
        inventory = ModelTargetInventory(offline, assets.manifest.tenant_id)
    else:
        inventory = _model_inventory(assets.manifest.model_env_file, assets.manifest.tenant_id)
    return ReferenceAgentStartupBindings(
        ReferenceCognitiveBindings(
            collectors["model"],
            inventory,
            targets,
            legacy_counter=assets.counters.current if assets.counters is not None else None,
            historical_counters=assets.historical_counters,
        ),
        assets.historical_counters,
    )
