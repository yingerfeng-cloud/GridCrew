"""M3 delivery composition with exact model reads and explicit collector purposes."""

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

from gridcrew_worker_artifact.delivery_factory import DeliveryBindings


async def load_delivery_bindings(settings: Settings) -> DeliveryBindings:
    assets = load_worker_runtime_assets(settings, "artifact")
    targets = load_connector_targets(settings.connector_target_manifest_path)
    collectors = await resolve_runtime_collectors(settings, assets)
    return DeliveryBindings(
        collectors["delivery"],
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
        collectors["capability"],
    )
