"""Compose original source readers; no generation, credential resolution or release writes."""

from functools import partial

from gridcrew_application.evaluation_adjudications import EvaluationAdjudicationService
from gridcrew_application.evaluation_history_member_sources import (
    EvaluationHistoryMemberSourceService,
)
from gridcrew_application.evaluation_input_rechecks import HistoricalChatCounters
from gridcrew_application.evaluation_observers import pinned_evaluation_rules
from gridcrew_application.evaluation_privacy_openings import EvaluationPrivacyOpeningService
from gridcrew_config import Settings
from gridcrew_persistence.evaluation_content_sources import SqlEvaluationContentSources
from gridcrew_persistence.evaluation_delivery_sources import SqlEvaluationDeliverySources
from gridcrew_persistence.evaluation_preparation_sources import SqlEvaluationPreparationSources
from gridcrew_temporal_workflows.evaluation_history import TemporalEvaluationHistoryReader
from sqlalchemy.ext.asyncio import AsyncEngine
from temporalio.client import Client

from gridcrew_worker_agent.evaluation_cost_sources import _evaluation_cost_sources
from gridcrew_worker_agent.evaluation_journal_reconciliation import (
    _evaluation_journal_reconciliation,
)
from gridcrew_worker_agent.evaluation_sources import _evaluation_content_sources


def evaluation_adjudications(
    settings: Settings,
    engine: AsyncEngine,
    client: Client,
    *,
    counters: HistoricalChatCounters | None = None,
) -> EvaluationAdjudicationService:
    return _evaluation_adjudications(settings, engine, client, counters=counters)


def _evaluation_adjudications(
    settings: Settings,
    engine: AsyncEngine,
    client: Client,
    *,
    counters: HistoricalChatCounters | None = None,
    usage_based: bool = False,
) -> EvaluationAdjudicationService:
    contents = _evaluation_content_sources(
        settings, engine, client, counters=counters, usage_based=usage_based
    )
    reader = contents._contents
    assert isinstance(reader, SqlEvaluationContentSources)
    costs = _evaluation_cost_sources(
        settings, engine, client, counters=counters, usage_based=usage_based
    )
    return EvaluationAdjudicationService(
        contents._native,
        reader,
        costs._costs,
        _evaluation_journal_reconciliation(
            settings, engine, client, counters=counters, usage_based=usage_based
        ),
        reader._inventory._authorization,
        deliveries=SqlEvaluationDeliverySources(reader),
        preparations=SqlEvaluationPreparationSources(
            reader._inventory._sessions, reader._inventory._authorization, reader._inventory._tasks
        ),
        history_members=EvaluationHistoryMemberSourceService(
            contents._native, TemporalEvaluationHistoryReader(client)
        ),
        privacy_openings=EvaluationPrivacyOpeningService(reader._inventory._artifacts),
        current_rules=partial(pinned_evaluation_rules, usage_based=True)
        if usage_based
        else pinned_evaluation_rules,
        allow_usage_based=usage_based,
    )
