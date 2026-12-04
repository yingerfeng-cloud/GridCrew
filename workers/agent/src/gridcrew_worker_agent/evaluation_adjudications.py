"""Compose original source readers; no generation, credential resolution or release writes."""

from functools import partial
from uuid import UUID

from gridcrew_application import AuthorizationSubject, InvalidMutation
from gridcrew_application.evaluation_adjudications import EvaluationAdjudicationService
from gridcrew_application.evaluation_history_member_sources import (
    EvaluationHistoryMemberSourceService,
)
from gridcrew_application.evaluation_input_rechecks import HistoricalChatCounters
from gridcrew_application.evaluation_observers import pinned_evaluation_rules
from gridcrew_application.evaluation_privacy_factories import sealed_privacy_sources
from gridcrew_application.evaluation_privacy_openings import EvaluationPrivacyOpeningService
from gridcrew_application.evaluation_privacy_runtime_openings import ProtectedRuntimeOpenings
from gridcrew_application.evaluation_privacy_sealed_sources import (
    SealedPrivacySupplementReader,
    validate_sealed_registration,
)
from gridcrew_config import Settings
from gridcrew_observability.privacy_sealed_host import decode_sealed_host
from gridcrew_persistence.evaluation_content_sources import SqlEvaluationContentSources
from gridcrew_persistence.evaluation_delivery_sources import SqlEvaluationDeliverySources
from gridcrew_persistence.evaluation_preparation_sources import SqlEvaluationPreparationSources
from gridcrew_persistence.evaluation_privacy_index import SqlPrivacyWindowIndex
from gridcrew_persistence.evaluation_privacy_runtime_openings import SqlRuntimeOpeningIndex
from gridcrew_temporal_workflows.evaluation_history import TemporalEvaluationHistoryReader
from gridcrew_temporal_workflows.evaluation_history_wire import TemporalHistoryWire
from sqlalchemy.ext.asyncio import AsyncEngine
from temporalio.client import Client

from gridcrew_worker_agent.evaluation_cost_sources import _evaluation_cost_sources
from gridcrew_worker_agent.evaluation_journal_reconciliation import (
    _evaluation_journal_reconciliation,
)
from gridcrew_worker_agent.evaluation_privacy_guard import EvaluationSealedClosureGuard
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
    queries = contents._native._queries
    deliveries = SqlEvaluationDeliverySources(reader)
    wire = TemporalHistoryWire()
    privacy, _sealed = sealed_privacy_sources(
        artifacts=reader._inventory._artifacts,
        index=SqlPrivacyWindowIndex(
            reader._inventory._sessions,
            reader._inventory._authorization,
            sealed_window_verifier=validate_sealed_registration,
        ),
        queries=queries,
        native=contents._native,
        contents=reader,
        deliveries=deliveries,
        host_decoder=decode_sealed_host,
        wire=wire,
        environment=settings.env.value,
    )
    assert isinstance(privacy._sources, SealedPrivacySupplementReader)
    return EvaluationAdjudicationService(
        contents._native,
        reader,
        costs._costs,
        _evaluation_journal_reconciliation(
            settings,
            engine,
            client,
            counters=counters,
            usage_based=usage_based,
            contents=contents,
            sealed=_sealed,
        ),
        reader._inventory._authorization,
        deliveries=deliveries,
        preparations=SqlEvaluationPreparationSources(
            reader._inventory._sessions, reader._inventory._authorization, reader._inventory._tasks
        ),
        history_members=EvaluationHistoryMemberSourceService(
            contents._native,
            TemporalEvaluationHistoryReader(client),
            wire=wire,
            runtime_sources=privacy._sources,
            run_queries=contents._native._queries,
        ),
        privacy_openings=EvaluationPrivacyOpeningService(
            reader._inventory._artifacts,
            runtime=ProtectedRuntimeOpenings(
                SqlRuntimeOpeningIndex(reader._inventory._sessions), reader._inventory._artifacts
            ),
        ),
        privacy=privacy,
        current_rules=partial(pinned_evaluation_rules, usage_based=True)
        if usage_based
        else pinned_evaluation_rules,
        allow_usage_based=usage_based,
        source_session=_sealed.cohort,
        run_source_session=partial(reader._materialization.cohort, sealed=_sealed)
        if reader._materialization is not None
        else None,
    )


class _DeferredSourceClosure:
    def __init__(
        self, settings: Settings, engine: AsyncEngine, collector: AuthorizationSubject, run_id: UUID
    ) -> None:
        self.settings, self.engine, self.collector, self.run_id = (
            settings,
            engine,
            collector,
            run_id,
        )

    async def require_closed(self, client: Client) -> None:
        # The existing evaluation-only entry supplies its connected native
        # client. No second connection, poller, inventory or key is constructed.
        sources = _evaluation_adjudications(self.settings, self.engine, client, usage_based=True)
        if sources._privacy is None or not isinstance(
            sources._privacy._sources, SealedPrivacySupplementReader
        ):
            raise InvalidMutation(
                "Evaluation guard requires actual protected sealed-source composition"
            )
        guard = EvaluationSealedClosureGuard(
            self.collector,
            self.run_id,
            sources._native._queries,
            sources._native,
            sources._privacy._sources._sealed,
            expected_namespace=self.settings.temporal_namespace,
        )
        await guard.require_closed(client)


def evaluation_source_closure_guard(
    settings: Settings, engine: AsyncEngine, collector: AuthorizationSubject, run_id: UUID
) -> _DeferredSourceClosure:
    """Bind the actual source factory before the entry connects, then guard before polling.

    Engine ownership stays with the caller, as for the original closed-cost
    collector. Actual source construction uses the entry's client after connect.
    """
    return _DeferredSourceClosure(settings, engine, collector, run_id)
