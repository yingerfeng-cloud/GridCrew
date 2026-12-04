"""Default private journal collection composition, with original native/M1 read rights."""

from importlib.resources import files

from gridcrew_application.connector_environments import ConnectorEnvironmentService
from gridcrew_application.evaluation_input_rechecks import HistoricalChatCounters
from gridcrew_application.evaluation_journal_archives import EvaluationJournalArchives
from gridcrew_application.evaluation_journal_boundaries import EvaluationJournalNativeBoundaries
from gridcrew_application.evaluation_journal_closings import EvaluationJournalClosingService
from gridcrew_application.evaluation_privacy_factories import sealed_runtime_reader
from gridcrew_application.evaluation_privacy_sealed_sources import validate_sealed_registration
from gridcrew_application.registry import RegistryService
from gridcrew_config import Settings
from gridcrew_persistence.connector_environments import SqlConnectorEnvironmentStore
from gridcrew_persistence.evaluation_journal_closings import SqlEvaluationJournalClosings
from gridcrew_persistence.evaluation_model_sources import SqlEvaluationModelSources
from gridcrew_persistence.evaluation_privacy_index import SqlPrivacyWindowIndex
from gridcrew_persistence.registry import SqlRegistryStore
from gridcrew_tool_gateway.connector_credentials import SyntheticConnectorCredentials
from gridcrew_tool_gateway.connector_target_configuration import load_connector_targets
from gridcrew_tool_gateway.deployment_catalog import packaged_deployment_catalog
from gridcrew_tool_gateway.evaluation_journal_closings import (
    GatewayEvaluationJournalWindows,
)
from gridcrew_tool_gateway.evaluation_journal_fences import GatewayEvaluationJournalFences
from gridcrew_tool_gateway.evaluation_journals import GatewayEvaluationJournalReader
from gridcrew_tool_gateway.registry_diagnostic_authority import RegistryDiagnosticAuthority
from gridcrew_tool_gateway.service_fences import ExclusiveSourceFenceGateway
from gridcrew_tool_gateway.service_journals import ReadOnlyJournalGateway
from sqlalchemy.ext.asyncio import AsyncEngine
from temporalio.client import Client

from gridcrew_worker_agent.evaluation_sources import _evaluation_model_sources


def evaluation_journal_closings(
    settings: Settings, engine: AsyncEngine, client: Client
) -> EvaluationJournalClosingService:
    return _evaluation_journal_closings(settings, engine, client)


def _evaluation_journal_closings(
    settings: Settings,
    engine: AsyncEngine,
    client: Client,
    *,
    counters: HistoricalChatCounters | None = None,
    usage_based: bool = False,
) -> EvaluationJournalClosingService:
    model_sources = _evaluation_model_sources(
        settings, engine, client, counters=counters, usage_based=usage_based
    )
    models = model_sources._models
    assert isinstance(models, SqlEvaluationModelSources)
    targets = load_connector_targets(settings.connector_target_manifest_path)
    credentials = SyntheticConnectorCredentials(targets)
    registry = RegistryService(
        models._authorization,
        SqlRegistryStore.from_engine(engine),
        packaged_deployment_catalog(files("gridcrew_temporal_workflows")),
    )
    environments = ConnectorEnvironmentService(
        models._authorization,
        SqlConnectorEnvironmentStore.from_engine(engine),
        registry,
        targets,
    )
    authority = RegistryDiagnosticAuthority(models._authorization, registry, environments)
    gateway = ReadOnlyJournalGateway(
        authority,
        credentials,
    )
    sealed = sealed_runtime_reader(
        models._artifacts,
        SqlPrivacyWindowIndex(
            models._sessions,
            models._authorization,
            sealed_window_verifier=validate_sealed_registration,
        ),
    )
    return EvaluationJournalClosingService(
        model_sources._native._queries,
        EvaluationJournalNativeBoundaries(
            model_sources._native, interrupted_cases=sealed.interrupted_cases
        ),
        GatewayEvaluationJournalReader(gateway, environments),
        GatewayEvaluationJournalWindows(gateway),
        EvaluationJournalArchives(models._artifacts),
        SqlEvaluationJournalClosings(models._sessions, models._authorization),
        fences=GatewayEvaluationJournalFences(ExclusiveSourceFenceGateway(authority, credentials)),
    )
