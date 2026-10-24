"""Historical reconciliation; no model/Connector secrets, business HTTP or Task execution."""

from gridcrew_application.evaluation_input_rechecks import HistoricalChatCounters
from gridcrew_application.evaluation_journal_archives import EvaluationJournalArchives
from gridcrew_application.evaluation_journal_boundaries import EvaluationJournalNativeBoundaries
from gridcrew_application.evaluation_journal_reconciliation import (
    EvaluationJournalReconciliationService,
)
from gridcrew_application.evaluation_journal_sources import EvaluationJournalCapturedSourceService
from gridcrew_config import Settings
from gridcrew_persistence.evaluation_content_sources import SqlEvaluationContentSources
from gridcrew_persistence.evaluation_journal_requests import SqlEvaluationJournalRequests
from gridcrew_persistence.evaluation_journal_sources import SqlEvaluationJournalSources
from sqlalchemy.ext.asyncio import AsyncEngine
from temporalio.client import Client

from gridcrew_worker_agent.evaluation_sources import _evaluation_content_sources


def evaluation_journal_reconciliation(
    settings: Settings,
    engine: AsyncEngine,
    client: Client,
    *,
    counters: HistoricalChatCounters | None = None,
) -> EvaluationJournalReconciliationService:
    return _evaluation_journal_reconciliation(settings, engine, client, counters=counters)


def _evaluation_journal_reconciliation(
    settings: Settings,
    engine: AsyncEngine,
    client: Client,
    *,
    counters: HistoricalChatCounters | None = None,
    usage_based: bool = False,
) -> EvaluationJournalReconciliationService:
    contents = _evaluation_content_sources(
        settings, engine, client, counters=counters, usage_based=usage_based
    )
    reader = contents._contents
    assert isinstance(reader, SqlEvaluationContentSources)
    inventory = reader._inventory
    assert reader._publication_environments is not None
    sources = SqlEvaluationJournalSources(
        inventory._sessions, inventory._authorization, reader._publication_environments
    )
    native = contents._native
    return EvaluationJournalReconciliationService(
        EvaluationJournalCapturedSourceService(
            native._queries,
            EvaluationJournalNativeBoundaries(native),
            EvaluationJournalArchives(inventory._artifacts),
            sources,
        ),
        native,
        SqlEvaluationJournalRequests(reader),
        inventory._authorization,
    )
