"""Historical cost composition. No model/Connector credentials or ledger mutation."""

from gridcrew_application.evaluation_cost_sources import EvaluationCostSourceService
from gridcrew_application.evaluation_input_rechecks import HistoricalChatCounters
from gridcrew_config import Settings
from gridcrew_model_gateway.reference_prices import FrozenPublicModelPrices
from gridcrew_persistence.evaluation_cost_sources import SqlEvaluationCostSources
from gridcrew_persistence.evaluation_model_sources import SqlEvaluationModelSources
from sqlalchemy.ext.asyncio import AsyncEngine
from temporalio.client import Client

from gridcrew_worker_agent.evaluation_sources import _evaluation_model_sources


def evaluation_cost_sources(
    settings: Settings,
    engine: AsyncEngine,
    client: Client,
    *,
    counters: HistoricalChatCounters | None = None,
) -> EvaluationCostSourceService:
    return _evaluation_cost_sources(settings, engine, client, counters=counters)


def _evaluation_cost_sources(
    settings: Settings,
    engine: AsyncEngine,
    client: Client,
    *,
    counters: HistoricalChatCounters | None = None,
    usage_based: bool = False,
) -> EvaluationCostSourceService:
    model_service = _evaluation_model_sources(
        settings, engine, client, counters=counters, usage_based=usage_based
    )
    models = model_service._models
    assert isinstance(models, SqlEvaluationModelSources)
    return EvaluationCostSourceService(
        model_service._native,
        SqlEvaluationCostSources(
            models,
            test_costs_enabled=usage_based,
            reference_prices=FrozenPublicModelPrices() if usage_based else None,
        ),
        models._authorization,
    )
