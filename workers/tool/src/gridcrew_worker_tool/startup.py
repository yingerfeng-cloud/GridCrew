"""M3 Tool composition from read-only model assets; no model credential loader."""

from gridcrew_config import Settings
from gridcrew_model_gateway.read_derivations import (
    encode_chat_payload_for_read as encode_chat_payload,
)
from gridcrew_model_gateway.rejection import is_unaccepted_model_request
from gridcrew_model_gateway.transport_receipt import (
    ModelCandidateDecoder,
    normalize_transport_receipt,
)
from gridcrew_persistence.decision_reading import DecisionReadAssets
from gridcrew_persistence.worker_runtime import (
    load_worker_runtime_assets,
    resolve_runtime_collectors,
)
from gridcrew_tool_gateway.connector_target_configuration import load_connector_targets

from gridcrew_worker_tool.capability_factory import CapabilityBindings


async def load_capability_bindings(settings: Settings) -> CapabilityBindings:
    assets = load_worker_runtime_assets(settings, "tool")
    targets = load_connector_targets(settings.connector_target_manifest_path)
    collectors = await resolve_runtime_collectors(settings, assets)
    return CapabilityBindings(
        collectors["capability"],
        DecisionReadAssets(
            collectors["model"],
            assets.counters.current,
            encode_chat_payload,
            normalize_transport_receipt,
            ModelCandidateDecoder(),
            is_unaccepted_model_request,
            historical_counters=assets.counters.historical,
        ),
        targets,
    )
