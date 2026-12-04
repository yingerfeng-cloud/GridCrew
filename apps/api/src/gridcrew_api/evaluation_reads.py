"""API read composition over existing SQL/Temporal/M1 sources, never generation or capture."""

from functools import partial
from importlib.resources import files
from typing import Protocol

from gridcrew_application import ArtifactService, AuthorizationService, TaskService
from gridcrew_application.agent_decisions import AgentDecisionChecker
from gridcrew_application.connector_environments import ConnectorEnvironmentService
from gridcrew_application.connector_target_discovery import DiscoverableConnectorTargets
from gridcrew_application.evaluation_adjudications import EvaluationAdjudicationService
from gridcrew_application.evaluation_history_member_sources import (
    EvaluationHistoryMemberSourceService,
)
from gridcrew_application.evaluation_input_rechecks import HistoricalChatCounters
from gridcrew_application.evaluation_journal_archives import EvaluationJournalArchives
from gridcrew_application.evaluation_journal_boundaries import EvaluationJournalNativeBoundaries
from gridcrew_application.evaluation_journal_reconciliation import (
    EvaluationJournalReconciliationService,
)
from gridcrew_application.evaluation_journal_sources import EvaluationJournalCapturedSourceService
from gridcrew_application.evaluation_native_sources import EvaluationCaseNativeSourceService
from gridcrew_application.evaluation_observers import pinned_evaluation_rules
from gridcrew_application.evaluation_privacy_factories import sealed_privacy_sources
from gridcrew_application.evaluation_privacy_openings import EvaluationPrivacyOpeningService
from gridcrew_application.evaluation_privacy_runtime_openings import ProtectedRuntimeOpenings
from gridcrew_application.evaluation_privacy_sealed_sources import (
    SealedPrivacySupplementReader,
    validate_sealed_registration,
)
from gridcrew_application.evaluation_results import EvaluationResultAccess, EvaluationResultService
from gridcrew_application.evaluation_run_queries import EvaluationRunQueryService
from gridcrew_application.evaluation_suites import EvaluationSuiteService
from gridcrew_application.model_messages import CompiledModelOutput, ModelMessageComposer
from gridcrew_application.prior_fault_observations import PriorFaultObservationService
from gridcrew_application.registry import RegistryService
from gridcrew_application.runtime_policies import RuntimePolicyService
from gridcrew_config import Settings
from gridcrew_model_gateway.http_transport import encode_chat_payload
from gridcrew_model_gateway.input_estimates import (
    VisibleChatInputEstimator,
    encode_estimated_chat_payload,
)
from gridcrew_model_gateway.reference_prices import FrozenPublicModelPrices
from gridcrew_model_gateway.rejection import is_unaccepted_model_request
from gridcrew_model_gateway.transport_receipt import (
    ModelCandidateDecoder,
    normalize_transport_receipt,
)
from gridcrew_object_store import S3ObjectStore
from gridcrew_observability.privacy_sealed_host import decode_sealed_host
from gridcrew_persistence import SqlTaskCommandStore
from gridcrew_persistence.connector_environments import SqlConnectorEnvironmentStore
from gridcrew_persistence.evaluation_approval_authorizations import (
    SqlEvaluationApprovalAuthorizations,
)
from gridcrew_persistence.evaluation_capability_sources import SqlEvaluationCapabilitySources
from gridcrew_persistence.evaluation_case_materialization import CaseSourceMaterialization
from gridcrew_persistence.evaluation_content_sources import SqlEvaluationContentSources
from gridcrew_persistence.evaluation_cost_sources import SqlEvaluationCostSources
from gridcrew_persistence.evaluation_decision_sources import SqlEvaluationDecisionSources
from gridcrew_persistence.evaluation_delivery_sources import SqlEvaluationDeliverySources
from gridcrew_persistence.evaluation_journal_requests import (
    SqlEvaluationJournalRequests,
    SqlEvaluationPriorFaultJournalRequests,
)
from gridcrew_persistence.evaluation_journal_sources import SqlEvaluationJournalSources
from gridcrew_persistence.evaluation_message_sources import SqlEvaluationMessageSources
from gridcrew_persistence.evaluation_model_sources import SqlEvaluationModelSources
from gridcrew_persistence.evaluation_preparation_sources import SqlEvaluationPreparationSources
from gridcrew_persistence.evaluation_privacy_index import SqlPrivacyWindowIndex
from gridcrew_persistence.evaluation_privacy_runtime_openings import SqlRuntimeOpeningIndex
from gridcrew_persistence.evaluation_results import SqlEvaluationResults
from gridcrew_temporal_workflows.evaluation_approvals import TemporalHistoricalApprovalReader
from gridcrew_temporal_workflows.evaluation_history import TemporalEvaluationHistoryReader
from gridcrew_temporal_workflows.evaluation_history_wire import TemporalHistoryWire
from gridcrew_temporal_workflows.model_execution import TemporalModelExecutionVerifier
from gridcrew_tool_gateway.agent_contracts import deployed_agent_contracts
from gridcrew_tool_gateway.deployment_catalog import packaged_deployment_catalog
from gridcrew_tool_gateway.platform_tools import _inspect_file
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from temporalio.client import Client


class EvaluationReadRuntime(Protocol):
    settings: Settings
    engine: AsyncEngine
    authorization: AuthorizationService
    tasks: TaskService
    artifacts: ArtifactService
    object_store: S3ObjectStore
    registry: RegistryService
    runtime_policies: RuntimePolicyService
    evaluation_run_queries: EvaluationRunQueryService
    evaluation_suites: EvaluationSuiteService
    prior_fault_observations: PriorFaultObservationService


def evaluation_result_reader(
    runtime: EvaluationReadRuntime,
    client: Client,
    *,
    counters: HistoricalChatCounters | None = None,
) -> EvaluationResultService:
    return _evaluation_result_reader(runtime, client, counters=counters)


def _evaluation_result_reader(
    runtime: EvaluationReadRuntime,
    client: Client,
    *,
    counters: HistoricalChatCounters | None = None,
    usage_based: bool = False,
) -> EvaluationResultService:
    r = runtime
    materialization = CaseSourceMaterialization(r.authorization) if usage_based else None
    sessions = async_sessionmaker(r.engine, expire_on_commit=False)
    native = EvaluationCaseNativeSourceService(
        r.evaluation_run_queries,
        r.tasks,
        TemporalEvaluationHistoryReader(client),
        approvals=SqlTaskCommandStore.from_engine(r.engine),
        approval_authorizations=SqlEvaluationApprovalAuthorizations(
            sessions,
            r.authorization,
            r.tasks,
            r.artifacts,
            r.object_store,
            environment=r.settings.env.value,
        ),
    )
    models = SqlEvaluationModelSources(
        sessions,
        r.authorization,
        r.tasks,
        r.artifacts,
        r.object_store,
        normalize_transport_receipt,
        encode_chat_payload,
        environment=r.settings.env.value,
        counters=counters,
        observe_input_boundaries=True,
        privacy_run_queries=r.evaluation_run_queries,
        prior_fault_inputs=r.prior_fault_observations,
        estimated_inputs_enabled=usage_based,
        estimated_encoder=partial(encode_estimated_chat_payload, enabled=True)
        if usage_based
        else None,
        input_estimator=VisibleChatInputEstimator() if usage_based else None,
        rejection_classifier=is_unaccepted_model_request if usage_based else None,
        materialization=materialization,
    )
    deployment = packaged_deployment_catalog(files("gridcrew_temporal_workflows"))
    checker = AgentDecisionChecker(
        r.registry,
        r.runtime_policies,
        r.artifacts,
        TemporalModelExecutionVerifier(client),
        deployed_agent_contracts(),
        deployment,
    )
    decisions = SqlEvaluationDecisionSources(
        sessions,
        models,
        r.authorization,
        r.artifacts,
        r.object_store,
        checker,
        ModelCandidateDecoder(),
        environment=r.settings.env.value,
        estimated_inputs_enabled=usage_based,
        materialization=materialization,
        messages=SqlEvaluationMessageSources(
            sessions,
            r.authorization,
            r.artifacts,
            r.runtime_policies,
            r.object_store,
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
            environment=r.settings.env.value,
            estimated_inputs_enabled=usage_based,
            prior_fault_inputs=r.prior_fault_observations,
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
    )
    inventory = SqlEvaluationCapabilitySources(
        sessions,
        decisions,
        r.authorization,
        r.registry,
        r.artifacts,
        r.tasks,
        authorization_blobs=r.object_store,
        environment=r.settings.env.value,
        materialization=materialization,
    )
    environments = ConnectorEnvironmentService(
        r.authorization,
        SqlConnectorEnvironmentStore.from_engine(r.engine),
        r.registry,
        DiscoverableConnectorTargets(()),
    )
    contents = SqlEvaluationContentSources(
        inventory,
        decisions,
        deployed_agent_contracts(),
        partial(_inspect_file, bounded=True),
        publication_environments=environments,
        native_approvals=TemporalHistoricalApprovalReader(client),
        materialization=materialization,
    )
    deliveries = SqlEvaluationDeliverySources(contents)
    wire = TemporalHistoryWire()
    privacy, _sealed = sealed_privacy_sources(
        artifacts=r.artifacts,
        index=SqlPrivacyWindowIndex(
            sessions, r.authorization, sealed_window_verifier=validate_sealed_registration
        ),
        queries=r.evaluation_run_queries,
        native=native,
        contents=contents,
        deliveries=deliveries,
        host_decoder=decode_sealed_host,
        wire=wire,
        environment=r.settings.env.value,
    )
    journals = EvaluationJournalReconciliationService(
        EvaluationJournalCapturedSourceService(
            r.evaluation_run_queries,
            EvaluationJournalNativeBoundaries(native, interrupted_cases=_sealed.interrupted_cases),
            EvaluationJournalArchives(r.artifacts),
            SqlEvaluationJournalSources(sessions, r.authorization, environments),
        ),
        native,
        SqlEvaluationJournalRequests(contents),
        r.authorization,
        prior_faults=SqlEvaluationPriorFaultJournalRequests(r.prior_fault_observations),
    )
    assert isinstance(privacy._sources, SealedPrivacySupplementReader)
    adjudications = EvaluationAdjudicationService(
        native,
        contents,
        SqlEvaluationCostSources(
            models,
            test_costs_enabled=usage_based,
            reference_prices=FrozenPublicModelPrices() if usage_based else None,
        ),
        journals,
        r.authorization,
        deliveries=deliveries,
        preparations=SqlEvaluationPreparationSources(sessions, r.authorization, r.tasks),
        history_members=EvaluationHistoryMemberSourceService(
            native,
            TemporalEvaluationHistoryReader(client),
            wire=wire,
            runtime_sources=privacy._sources,
            run_queries=r.evaluation_run_queries,
        ),
        privacy_openings=EvaluationPrivacyOpeningService(
            r.artifacts,
            runtime=ProtectedRuntimeOpenings(SqlRuntimeOpeningIndex(sessions), r.artifacts),
        ),
        privacy=privacy,
        current_rules=partial(pinned_evaluation_rules, usage_based=True)
        if usage_based
        else pinned_evaluation_rules,
        allow_usage_based=usage_based,
        source_session=_sealed.cohort if materialization is not None else None,
        run_source_session=partial(materialization.cohort, sealed=_sealed)
        if materialization is not None
        else None,
    )
    return EvaluationResultService(
        adjudications,
        EvaluationResultAccess(r.authorization, r.evaluation_run_queries),
        r.artifacts,
        SqlEvaluationResults(sessions, r.authorization),
        suites=r.evaluation_suites,
    )
