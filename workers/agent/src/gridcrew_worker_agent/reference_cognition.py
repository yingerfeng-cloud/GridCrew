"""Prepared, default-disabled composition; the CLI and registered Worker do not select it."""

from dataclasses import dataclass, field

from gridcrew_application import AuthorizationSubject, InvalidMutation
from gridcrew_application.connector_targets import ConnectorTargetCatalog
from gridcrew_application.evaluation_input_rechecks import HistoricalChatCounters
from gridcrew_application.model_budget_observation import ModelBudgetObservation
from gridcrew_application.model_messages import ModelMessageTokenCounter
from gridcrew_config import Settings
from gridcrew_config.model_targets import ModelTargetInventory
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.model_sending import ModelInputTokenCount
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from gridcrew_observability.model import ModelTelemetry
from gridcrew_persistence.model_budget_admission import BudgetChargeVerification
from sqlalchemy.ext.asyncio import AsyncEngine
from temporalio.client import Client

from gridcrew_worker_agent.cognition import CognitiveActivities
from gridcrew_worker_agent.factory import CognitiveBindings, _compose_cognitive_activities


class UnavailableLegacyCounter:
    """A refusal for old inputs without retained assets, never a synthesized count."""

    def count(
        self,
        request: ModelCallInputs | ModelCallRequest,
        target: ModelTargetDescriptor,
        messages_json: bytes,
    ) -> ModelInputTokenCount:
        raise InvalidMutation("Original complete chat metering assets are unavailable")


@dataclass(frozen=True, slots=True, repr=False)
class ReferenceCognitiveBindings:
    collector: AuthorizationSubject
    inventory: ModelTargetInventory = field(repr=False)
    connector_targets: ConnectorTargetCatalog = field(repr=False)
    legacy_counter: ModelMessageTokenCounter | None = field(default=None, repr=False)
    charges: BudgetChargeVerification | None = field(default=None, repr=False)
    historical_counters: HistoricalChatCounters | None = field(default=None, repr=False)

    def controlled(self) -> CognitiveBindings:
        return CognitiveBindings(
            self.collector,
            self.inventory,
            self.legacy_counter if self.legacy_counter is not None else UnavailableLegacyCounter(),
            self.charges,
            self.connector_targets,
            historical_counters=self.historical_counters,
        )


def prepared_reference_cognitive_activities(
    settings: Settings,
    engine: AsyncEngine,
    client: Client,
    bindings: ReferenceCognitiveBindings,
    telemetry: ModelTelemetry | None = None,
    *,
    enabled: bool = False,
    budget_observation: ModelBudgetObservation | None = None,
) -> CognitiveActivities:
    # An automated continuation, a manifest reference, or available keys cannot
    # select this mode. No existing command or startup loader calls this entry.
    if enabled is not True:
        raise InvalidMutation("Prepared reference cognition is disabled")
    return _compose_cognitive_activities(
        settings,
        engine,
        client,
        bindings.controlled(),
        telemetry,
        budget_observation=budget_observation,
        reference_inputs=True,
    )
