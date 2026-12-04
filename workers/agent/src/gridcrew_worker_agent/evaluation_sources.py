"""Historical evaluation composition, independent of live model credentials and permits."""

from functools import partial
from importlib.resources import files

from gridcrew_application import ArtifactService, AuthorizationService, PlatformService, TaskService
from gridcrew_application.agent_decisions import AgentDecisionChecker
from gridcrew_application.connector_environments import ConnectorEnvironmentService
from gridcrew_application.connector_target_discovery import DiscoverableConnectorTargets
from gridcrew_application.evaluation_capability_sources import EvaluationCaseCapabilitySourceService
from gridcrew_application.evaluation_content_sources import EvaluationCaseContentSourceService
from gridcrew_application.evaluation_decision_sources import EvaluationCaseDecisionSourceService
from gridcrew_application.evaluation_input_rechecks import HistoricalChatCounters
from gridcrew_application.evaluation_model_sources import EvaluationCaseModelSourceService
from gridcrew_application.evaluation_native_sources import EvaluationCaseNativeSourceService
from gridcrew_application.evaluation_run_queries import EvaluationRunQueryService
from gridcrew_application.model_messages import CompiledModelOutput, ModelMessageComposer
from gridcrew_application.registry import RegistryService
from gridcrew_application.runtime_policies import RuntimePolicyService
from gridcrew_config import Settings
from gridcrew_model_gateway.http_transport import encode_chat_payload
from gridcrew_model_gateway.input_estimates import (
    VisibleChatInputEstimator,
    encode_estimated_chat_payload,
)
from gridcrew_model_gateway.rejection import is_unaccepted_model_request
from gridcrew_model_gateway.transport_receipt import (
    ModelCandidateDecoder,
    normalize_transport_receipt,
)
from gridcrew_object_store import S3ObjectStore
from gridcrew_persistence import (
    SqlArtifactStore,
    SqlAuthorizationReader,
    SqlPlatformStore,
    SqlSecurityAuditWriter,
    SqlTaskCommandStore,
    SqlTaskStore,
)
from gridcrew_persistence.connector_environments import SqlConnectorEnvironmentStore
from gridcrew_persistence.evaluation_approval_authorizations import (
    SqlEvaluationApprovalAuthorizations,
)
from gridcrew_persistence.evaluation_capability_sources import SqlEvaluationCapabilitySources
from gridcrew_persistence.evaluation_case_materialization import CaseSourceMaterialization
from gridcrew_persistence.evaluation_content_sources import SqlEvaluationContentSources
from gridcrew_persistence.evaluation_decision_sources import SqlEvaluationDecisionSources
from gridcrew_persistence.evaluation_message_sources import SqlEvaluationMessageSources
from gridcrew_persistence.evaluation_model_sources import SqlEvaluationModelSources
from gridcrew_persistence.evaluation_run_queries import SqlEvaluationRunQueries
from gridcrew_persistence.prior_fault_readers import prior_fault_reader_from_engine
from gridcrew_persistence.registry import SqlRegistryStore
from gridcrew_persistence.runtime_policies import SqlRuntimePolicyStore
from gridcrew_temporal_workflows.evaluation_approvals import TemporalHistoricalApprovalReader
from gridcrew_temporal_workflows.evaluation_history import TemporalEvaluationHistoryReader
from gridcrew_temporal_workflows.model_execution import TemporalModelExecutionVerifier
from gridcrew_tool_gateway.agent_contracts import deployed_agent_contracts
from gridcrew_tool_gateway.deployment_catalog import packaged_deployment_catalog
from gridcrew_tool_gateway.platform_tools import _inspect_file
from gridcrew_tool_gateway.prior_fault_sources import GatewayPriorFaultSource
from gridcrew_tool_gateway.registry_diagnostic_authority import RegistryDiagnosticAuthority
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from temporalio.client import Client


def evaluation_model_sources(
    settings: Settings,
    engine: AsyncEngine,
    client: Client,
    *,
    counters: HistoricalChatCounters | None = None,
) -> EvaluationCaseModelSourceService:
    return _evaluation_model_sources(settings, engine, client, counters=counters)


def _evaluation_model_sources(
    settings: Settings,
    engine: AsyncEngine,
    client: Client,
    *,
    counters: HistoricalChatCounters | None = None,
    usage_based: bool = False,
) -> EvaluationCaseModelSourceService:
    sessions: async_sessionmaker[AsyncSession] = async_sessionmaker(engine, expire_on_commit=False)
    authorization = AuthorizationService(
        SqlAuthorizationReader.from_engine(engine), SqlSecurityAuditWriter.from_engine(engine)
    )
    tasks = TaskService(
        authorization, SqlTaskStore.from_engine(engine), environment=settings.env.value
    )
    blobs = S3ObjectStore(settings)
    artifacts = ArtifactService(
        authorization,
        SqlArtifactStore.from_engine(engine),
        blobs,
        environment=settings.env.value,
        max_upload_bytes=settings.artifact_max_upload_bytes,
    )
    native = EvaluationCaseNativeSourceService(
        EvaluationRunQueryService(authorization, tasks, SqlEvaluationRunQueries(sessions)),
        tasks,
        TemporalEvaluationHistoryReader(client),
        approvals=SqlTaskCommandStore.from_engine(engine),
        approval_authorizations=SqlEvaluationApprovalAuthorizations(
            sessions, authorization, tasks, artifacts, blobs, environment=settings.env.value
        ),
    )
    deployment = packaged_deployment_catalog(files("gridcrew_temporal_workflows"))
    registry = RegistryService(authorization, SqlRegistryStore.from_engine(engine), deployment)
    environments = ConnectorEnvironmentService(
        authorization,
        SqlConnectorEnvironmentStore.from_engine(engine),
        registry,
        DiscoverableConnectorTargets(()),
    )
    prior_faults = prior_fault_reader_from_engine(
        engine,
        GatewayPriorFaultSource(
            RegistryDiagnosticAuthority(authorization, registry, environments),
            authorization,
            environments,
        ),
        authorization,
        artifacts,
        PlatformService(authorization, SqlPlatformStore.from_engine(engine)),
        environments,
    )
    return EvaluationCaseModelSourceService(
        native,
        SqlEvaluationModelSources(
            sessions,
            authorization,
            tasks,
            artifacts,
            blobs,
            normalize_transport_receipt,
            encode_chat_payload,
            environment=settings.env.value,
            counters=counters,
            observe_input_boundaries=True,
            privacy_run_queries=native._queries,
            prior_fault_inputs=prior_faults,
            estimated_inputs_enabled=usage_based,
            estimated_encoder=partial(encode_estimated_chat_payload, enabled=True)
            if usage_based
            else None,
            input_estimator=VisibleChatInputEstimator() if usage_based else None,
            rejection_classifier=is_unaccepted_model_request if usage_based else None,
            materialization=CaseSourceMaterialization(authorization) if usage_based else None,
        ),
    )


def evaluation_decision_sources(
    settings: Settings,
    engine: AsyncEngine,
    client: Client,
    *,
    counters: HistoricalChatCounters | None = None,
) -> EvaluationCaseDecisionSourceService:
    return _evaluation_decision_sources(settings, engine, client, counters=counters)


def _evaluation_decision_sources(
    settings: Settings,
    engine: AsyncEngine,
    client: Client,
    *,
    counters: HistoricalChatCounters | None = None,
    usage_based: bool = False,
) -> EvaluationCaseDecisionSourceService:
    model_service = _evaluation_model_sources(
        settings, engine, client, counters=counters, usage_based=usage_based
    )
    models = model_service._models
    assert isinstance(models, SqlEvaluationModelSources)
    deployment = packaged_deployment_catalog(files("gridcrew_temporal_workflows"))
    checker = AgentDecisionChecker(
        RegistryService(models._authorization, SqlRegistryStore.from_engine(engine), deployment),
        RuntimePolicyService(models._authorization, SqlRuntimePolicyStore.from_engine(engine)),
        models._artifacts,
        TemporalModelExecutionVerifier(client),
        deployed_agent_contracts(),
        deployment,
    )
    return EvaluationCaseDecisionSourceService(
        model_service._native,
        SqlEvaluationDecisionSources(
            models._sessions,
            models,
            models._authorization,
            models._artifacts,
            models._blobs,
            checker,
            ModelCandidateDecoder(),
            environment=settings.env.value,
            estimated_inputs_enabled=usage_based,
            materialization=models._materialization,
            messages=SqlEvaluationMessageSources(
                models._sessions,
                models._authorization,
                models._artifacts,
                checker._policies,
                models._blobs,
                ModelMessageComposer(
                    tuple(
                        CompiledModelOutput(v.contract, v.schema_bytes)
                        for v in (
                            checker.validator,
                            checker.semantic_validator,
                            checker.native_argument_validator,
                        )
                    ),
                    agent_capabilities=deployed_agent_contracts(),
                ),
                environment=settings.env.value,
                estimated_inputs_enabled=usage_based,
                prior_fault_inputs=models._prior_fault_inputs,
                reference_composer=ModelMessageComposer(
                    tuple(
                        CompiledModelOutput(v.contract, v.schema_bytes)
                        for v in (
                            checker.validator,
                            checker.semantic_validator,
                            checker.native_argument_validator,
                        )
                    ),
                    agent_capabilities=deployed_agent_contracts(),
                    compact_schema_annotations=True,
                )
                if usage_based
                else None,
            ),
        ),
    )


def evaluation_capability_sources(
    settings: Settings,
    engine: AsyncEngine,
    client: Client,
    *,
    counters: HistoricalChatCounters | None = None,
) -> EvaluationCaseCapabilitySourceService:
    return _evaluation_capability_sources(settings, engine, client, counters=counters)


def _evaluation_capability_sources(
    settings: Settings,
    engine: AsyncEngine,
    client: Client,
    *,
    counters: HistoricalChatCounters | None = None,
    usage_based: bool = False,
) -> EvaluationCaseCapabilitySourceService:
    decision_service = _evaluation_decision_sources(
        settings, engine, client, counters=counters, usage_based=usage_based
    )
    decisions = decision_service._decisions
    assert isinstance(decisions, SqlEvaluationDecisionSources)
    assert isinstance(decisions._models, SqlEvaluationModelSources)
    return EvaluationCaseCapabilitySourceService(
        decision_service._native,
        SqlEvaluationCapabilitySources(
            decisions._sessions,
            decisions,
            decisions._authorization,
            decisions._checker._registry,
            decisions._artifacts,
            decisions._models._tasks,
            authorization_blobs=decisions._models._blobs,
            environment=settings.env.value,
            materialization=decisions._materialization,
        ),
    )


def evaluation_content_sources(
    settings: Settings,
    engine: AsyncEngine,
    client: Client,
    *,
    counters: HistoricalChatCounters | None = None,
) -> EvaluationCaseContentSourceService:
    return _evaluation_content_sources(settings, engine, client, counters=counters)


def _evaluation_content_sources(
    settings: Settings,
    engine: AsyncEngine,
    client: Client,
    *,
    counters: HistoricalChatCounters | None = None,
    usage_based: bool = False,
) -> EvaluationCaseContentSourceService:
    capability_service = _evaluation_capability_sources(
        settings, engine, client, counters=counters, usage_based=usage_based
    )
    inventory = capability_service._capabilities
    assert isinstance(inventory, SqlEvaluationCapabilitySources)
    decisions = inventory._decisions
    assert isinstance(decisions, SqlEvaluationDecisionSources)
    return EvaluationCaseContentSourceService(
        capability_service._native,
        SqlEvaluationContentSources(
            inventory,
            decisions,
            deployed_agent_contracts(),
            partial(_inspect_file, bounded=True),
            publication_environments=ConnectorEnvironmentService(
                inventory._authorization,
                SqlConnectorEnvironmentStore.from_engine(engine),
                inventory._registry,
                DiscoverableConnectorTargets(()),
            ),
            native_approvals=TemporalHistoricalApprovalReader(client),
            materialization=inventory._materialization,
        ),
    )
