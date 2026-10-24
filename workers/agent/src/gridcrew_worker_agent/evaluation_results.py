"""Default immutable-result collector; no credentials, dispatch or publication."""

from gridcrew_application.evaluation_input_rechecks import HistoricalChatCounters
from gridcrew_application.evaluation_results import EvaluationResultAccess, EvaluationResultService
from gridcrew_config import Settings
from gridcrew_persistence.evaluation_content_sources import SqlEvaluationContentSources
from gridcrew_persistence.evaluation_results import SqlEvaluationResults
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from temporalio.client import Client

from gridcrew_worker_agent.evaluation_adjudications import _evaluation_adjudications


def evaluation_results(
    settings: Settings,
    engine: AsyncEngine,
    client: Client,
    *,
    counters: HistoricalChatCounters | None = None,
) -> EvaluationResultService:
    return _evaluation_results(settings, engine, client, counters=counters)


def _evaluation_results(
    settings: Settings,
    engine: AsyncEngine,
    client: Client,
    *,
    counters: HistoricalChatCounters | None = None,
    usage_based: bool = False,
) -> EvaluationResultService:
    adjudications = _evaluation_adjudications(
        settings, engine, client, counters=counters, usage_based=usage_based
    )
    contents = adjudications._contents
    assert isinstance(contents, SqlEvaluationContentSources)
    authorization = contents._inventory._authorization
    return EvaluationResultService(
        adjudications,
        EvaluationResultAccess(authorization, adjudications._native._queries),
        contents._inventory._artifacts,
        SqlEvaluationResults(async_sessionmaker(engine, expire_on_commit=False), authorization),
    )
