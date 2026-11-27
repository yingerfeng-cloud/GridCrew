"""Historical reconciliation; no model/Connector secrets, business HTTP or Task execution."""

from gridcrew_application import PlatformService
from gridcrew_application.evaluation_content_sources import EvaluationCaseContentSourceService
from gridcrew_application.evaluation_input_rechecks import HistoricalChatCounters
from gridcrew_application.evaluation_journal_archives import EvaluationJournalArchives
from gridcrew_application.evaluation_journal_boundaries import EvaluationJournalNativeBoundaries
from gridcrew_application.evaluation_journal_reconciliation import (
    EvaluationJournalReconciliationService,
)
from gridcrew_application.evaluation_journal_sources import EvaluationJournalCapturedSourceService
from gridcrew_application.evaluation_privacy_factories import sealed_runtime_reader
from gridcrew_application.evaluation_privacy_sealed_sources import (
    SealedRuntimeSourceReader,
    validate_sealed_registration,
)
from gridcrew_config import Settings
from gridcrew_persistence.evaluation_content_sources import SqlEvaluationContentSources
from gridcrew_persistence.evaluation_journal_requests import (
    SqlEvaluationJournalRequests,
    SqlEvaluationPriorFaultJournalRequests,
)
from gridcrew_persistence.evaluation_journal_sources import SqlEvaluationJournalSources
from gridcrew_persistence.evaluation_privacy_index import SqlPrivacyWindowIndex
from gridcrew_persistence.platform import SqlPlatformStore
from gridcrew_persistence.prior_fault_readers import prior_fault_reader_from_engine
from gridcrew_tool_gateway.prior_fault_sources import GatewayPriorFaultSource
from gridcrew_tool_gateway.registry_diagnostic_authority import RegistryDiagnosticAuthority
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
    contents: EvaluationCaseContentSourceService | None = None,
    sealed: SealedRuntimeSourceReader | None = None,
) -> EvaluationJournalReconciliationService:
    if contents is None:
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
    if sealed is None:
        sealed = sealed_runtime_reader(
            inventory._artifacts,
            SqlPrivacyWindowIndex(
                inventory._sessions,
                inventory._authorization,
                sealed_window_verifier=validate_sealed_registration,
            ),
        )
    prior_faults = prior_fault_reader_from_engine(
        engine,
        GatewayPriorFaultSource(
            RegistryDiagnosticAuthority(
                inventory._authorization, inventory._registry, reader._publication_environments
            ),
            inventory._authorization,
            reader._publication_environments,
        ),
        inventory._authorization,
        inventory._artifacts,
        PlatformService(inventory._authorization, SqlPlatformStore.from_engine(engine)),
        reader._publication_environments,
    )
    return EvaluationJournalReconciliationService(
        EvaluationJournalCapturedSourceService(
            native._queries,
            EvaluationJournalNativeBoundaries(native, interrupted_cases=sealed.interrupted_cases),
            EvaluationJournalArchives(inventory._artifacts),
            sources,
        ),
        native,
        SqlEvaluationJournalRequests(reader),
        inventory._authorization,
        prior_faults=SqlEvaluationPriorFaultJournalRequests(prior_faults),
    )
