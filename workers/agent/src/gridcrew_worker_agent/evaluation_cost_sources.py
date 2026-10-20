"""Historical cost composition. No model/Connector credentials or ledger mutation."""

from gridcrew_application.evaluation_cost_sources import EvaluationCostSourceService
from gridcrew_application.evaluation_input_rechecks import HistoricalChatCounters
from gridcrew_config import Settings
from gridcrew_persistence.evaluation_cost_sources import SqlEvaluationCostSources
from gridcrew_persistence.evaluation_model_sources import SqlEvaluationModelSources
from sqlalchemy.ext.asyncio import AsyncEngine
from temporalio.client import Client

from gridcrew_worker_agent.evaluation_sources import evaluation_model_sources


def evaluation_cost_sources(
    settings: Settings,
    engine: AsyncEngine,
    client: Client,
    *,
    counters: HistoricalChatCounters | None = None,
) -> EvaluationCostSourceService:
    model_service = evaluation_model_sources(settings, engine, client, counters=counters)
    models = model_service._models
    assert isinstance(models, SqlEvaluationModelSources)
    return EvaluationCostSourceService(
        model_service._native, SqlEvaluationCostSources(models), models._authorization
    )
