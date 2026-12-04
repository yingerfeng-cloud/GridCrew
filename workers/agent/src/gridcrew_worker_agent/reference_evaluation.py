"""One prepared evaluation composition over the original result and source services."""

from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_input_rechecks import HistoricalChatCounters
from gridcrew_application.evaluation_results import EvaluationResultService
from gridcrew_config import Settings
from sqlalchemy.ext.asyncio import AsyncEngine
from temporalio.client import Client

from gridcrew_worker_agent.evaluation_results import _evaluation_results


def prepared_reference_evaluation_results(
    settings: Settings,
    engine: AsyncEngine,
    client: Client,
    *,
    counters: HistoricalChatCounters | None = None,
    enabled: bool = False,
) -> EvaluationResultService:
    if enabled is not True:
        raise InvalidMutation("Prepared reference evaluation is disabled")
    return _evaluation_results(settings, engine, client, counters=counters, usage_based=True)
