"""Default immutable-result collector; no credentials, dispatch or publication."""

from gridcrew_application.evaluation_input_rechecks import HistoricalChatCounters
from gridcrew_application.evaluation_results import EvaluationResultAccess, EvaluationResultService
from gridcrew_config import Settings
from gridcrew_persistence.evaluation_content_sources import SqlEvaluationContentSources
from gridcrew_persistence.evaluation_results import SqlEvaluationResults
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from temporalio.client import Client

from gridcrew_worker_agent.evaluation_adjudications import evaluation_adjudications


def evaluation_results(
    settings: Settings,
    engine: AsyncEngine,
    client: Client,
    *,
    counters: HistoricalChatCounters | None = None,
) -> EvaluationResultService:
    adjudications = evaluation_adjudications(settings, engine, client, counters=counters)
    contents = adjudications._contents
    assert isinstance(contents, SqlEvaluationContentSources)
    authorization = contents._inventory._authorization
    return EvaluationResultService(
        adjudications,
        EvaluationResultAccess(authorization, adjudications._native._queries),
        contents._inventory._artifacts,
        SqlEvaluationResults(async_sessionmaker(engine, expire_on_commit=False), authorization),
    )
