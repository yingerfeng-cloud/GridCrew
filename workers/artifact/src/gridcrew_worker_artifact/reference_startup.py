"""Prepared Artifact role reads, without model credentials or send services."""

from functools import partial

from gridcrew_config import Settings
from gridcrew_model_gateway.read_derivations import (
    VisibleChatReadEstimator as VisibleChatInputEstimator,
)
from gridcrew_model_gateway.read_derivations import (
    encode_chat_payload_for_read as encode_chat_payload,
)
from gridcrew_model_gateway.read_derivations import (
    encode_estimated_chat_payload_for_read as encode_estimated_chat_payload,
)
from gridcrew_model_gateway.rejection import is_unaccepted_model_request
from gridcrew_model_gateway.transport_receipt import (
    ModelCandidateDecoder,
    normalize_transport_receipt,
)
from gridcrew_persistence.decision_reading import DecisionReadAssets
from gridcrew_persistence.worker_runtime import (
    load_reference_worker_runtime_assets,
    resolve_runtime_collectors,
)
from gridcrew_tool_gateway.connector_target_configuration import load_connector_targets

from gridcrew_worker_artifact.delivery_factory import DeliveryBindings


async def load_reference_delivery_bindings(
    settings: Settings, *, enabled: bool = False
) -> DeliveryBindings:
    assets = load_reference_worker_runtime_assets(settings, "artifact", enabled=enabled)
    targets = load_connector_targets(settings.connector_target_manifest_path)
    collectors = await resolve_runtime_collectors(settings, assets)
    return DeliveryBindings(
        collectors["delivery"],
        DecisionReadAssets(
            collectors["model"],
            assets.current_counter,
            encode_chat_payload,
            normalize_transport_receipt,
            ModelCandidateDecoder(),
            is_unaccepted_model_request,
            historical_counters=assets.historical_counters,
            estimated_inputs_enabled=True,
            estimated_encoder=partial(encode_estimated_chat_payload, enabled=True),
            input_estimator=VisibleChatInputEstimator(),
        ),
        targets,
        collectors["capability"],
    )
