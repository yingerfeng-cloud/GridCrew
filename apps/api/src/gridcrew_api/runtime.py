"""Infrastructure lifecycle behind the API boundary."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from functools import partial
from time import monotonic
from typing import Protocol

from gridcrew_application import (
    AccessControlService,
    ArtifactService,
    AuditService,
    AuthorizationService,
    AuthorizationSubject,
    ExecutionFactService,
    IdentityService,
    InvalidMutation,
    PlatformService,
    ScheduleRecord,
    ScheduleService,
    TaskCommandService,
    TaskService,
    WorkflowExecutionRecord,
    WorkforceService,
)
from gridcrew_application.connector_environments import ConnectorEnvironmentService
from gridcrew_application.employee_assembly import AssemblyDraftService
from gridcrew_application.evaluation_candidate_plans import CandidateEvaluationPlanService
from gridcrew_application.evaluation_datasets import EvaluationDatasetService
from gridcrew_application.evaluation_input_rechecks import HistoricalChatCounters
from gridcrew_application.evaluation_journals import EvaluationJournalOpeningService
from gridcrew_application.evaluation_native_sources import EvaluationCaseNativeSourceService
from gridcrew_application.evaluation_observers import pinned_evaluation_rules
from gridcrew_application.evaluation_privacy_openings import EvaluationPrivacyOpeningService
from gridcrew_application.evaluation_privacy_runtime_openings import ProtectedRuntimeOpenings
from gridcrew_application.evaluation_queries import EvaluationQueryService
from gridcrew_application.evaluation_run_queries import EvaluationRunQueryService
from gridcrew_application.evaluation_runs import (
    EvaluationCaseInputRegistrar,
    EvaluationRunAuthorizer,
)
from gridcrew_application.evaluation_sources import EvaluationSourceReader
from gridcrew_application.evaluation_suites import EvaluationSuiteService
from gridcrew_application.knowledge import KnowledgeService
from gridcrew_application.model_budget_enrollment import ModelBudgetEnrollmentService
from gridcrew_application.model_call_queries import TaskModelCallService
from gridcrew_application.policy import AuthorizationSnapshot
from gridcrew_application.position_blueprints import PlatformPositionService
from gridcrew_application.prior_fault_observations import PriorFaultObservationService
from gridcrew_application.registry import RegistryService
from gridcrew_application.runtime_policies import RuntimePolicyService
from gridcrew_application.source_intents import SourceIntentService
from gridcrew_application.source_registrations import SourceRegistrationService
from gridcrew_application.task_human_assignments import TaskHumanAssignmentValidator
from gridcrew_application.task_input_values import CheckedTaskAgentInputValues
from gridcrew_config import Environment, Settings
from gridcrew_contracts import (
    DependencyName,
    DependencyStatus,
    ScheduleSyncView,
    ServiceStatus,
    SmokeRequest,
    SmokeWorkflowInput,
    SmokeWorkflowResult,
)
from gridcrew_contracts.evaluation_runs import (
    EvaluationRunSnapshot,
    EvaluationSourceWindow,
    EvaluationSupplement,
)
from gridcrew_contracts.model_first_business import FILE_RELEASE_SUPPLEMENTS
from gridcrew_object_store import ObjectStoreProbe, S3ObjectStore
from gridcrew_observability import (
    ObservabilityRuntime,
    PrometheusSample,
    configure_observability,
    get_logger,
    query_gridcrew_metrics,
)
from gridcrew_persistence import (
    AuthenticationStore,
    DatabaseProbe,
    SqlAccessControlStore,
    SqlArtifactStore,
    SqlAuditStore,
    SqlAuthorizationReader,
    SqlExecutionFactStore,
    SqlIdentityStore,
    SqlPlatformStore,
    SqlScheduleStore,
    SqlSecurityAuditWriter,
    SqlTaskCommandStore,
    SqlTaskStore,
    SqlWorkforceStore,
    create_database_engine,
)
from gridcrew_persistence.connector_environments import SqlConnectorEnvironmentStore
from gridcrew_persistence.employee_assembly import SqlAssemblyDraftStore
from gridcrew_persistence.evaluation_candidate_plans import SqlCandidateEvaluationInspector
from gridcrew_persistence.evaluation_case_inputs import (
    SqlEvaluationActorReader,
    SqlEvaluationCaseInputs,
)
from gridcrew_persistence.evaluation_datasets import SqlEvaluationDatasetStore
from gridcrew_persistence.evaluation_privacy_runtime_openings import SqlRuntimeOpeningIndex
from gridcrew_persistence.evaluation_queries import SqlEvaluationReadCatalog
from gridcrew_persistence.evaluation_run_queries import SqlEvaluationRunQueries
from gridcrew_persistence.evaluation_runs import SqlEvaluationRunStore
from gridcrew_persistence.evaluation_sources import SqlEvaluationSourceProofStore
from gridcrew_persistence.evaluation_suites import SqlEvaluationSuiteStore
from gridcrew_persistence.formal_schedule_controls import compose_schedule_controls
from gridcrew_persistence.knowledge import SqlKnowledgeStore
from gridcrew_persistence.model_budget_enrollment import SqlModelBudgetEnrollmentStore
from gridcrew_persistence.model_call_queries import SqlTaskModelCallStore
from gridcrew_persistence.position_blueprints import SqlPlatformPositionStore
from gridcrew_persistence.prior_fault_observations import SqlPriorFaultStore
from gridcrew_persistence.registry import SqlRegistryStore
from gridcrew_persistence.runtime_policies import SqlRuntimePolicyStore
from gridcrew_persistence.source_intents import SqlSourceIntentStore
from gridcrew_persistence.source_reads import SqlSourceReadStore
from gridcrew_persistence.source_registrations import SqlSourceRegistrationStore
from gridcrew_persistence.task_approval_reviews import SqlTaskApprovalReviews
from gridcrew_persistence.task_input_value_sources import SqlTaskInputValueSource
from gridcrew_persistence.task_publication_recovery import SqlTaskPublicationRecovery
from gridcrew_temporal_workflows import (
    AGENT_TASK_QUEUE,
    DATA_CONVERTER,
    GridCrewPlatformSmokeWorkflow,
)
from gridcrew_temporal_workflows.evaluation_history import TemporalEvaluationHistoryReader
from gridcrew_temporal_workflows.evaluation_observation import TemporalEvaluationCollectionObserver
from gridcrew_temporal_workflows.runtime_logging import safe_temporal_runtime
from gridcrew_temporal_workflows.tracing import GridCrewTracingInterceptor
from gridcrew_temporal_workflows.worker_profiles import (
    WorkerRole,
    has_profiled_native_poller,
    required_worker_queues,
)
from gridcrew_tool_gateway.agent_contracts import deployed_agent_contracts
from gridcrew_tool_gateway.connector_credentials import SyntheticConnectorCredentials
from gridcrew_tool_gateway.document_connector import ReadOnlyDocumentGateway
from gridcrew_tool_gateway.evaluation_journals import GatewayEvaluationJournalReader
from gridcrew_tool_gateway.prior_fault_sources import GatewayPriorFaultSource
from gridcrew_tool_gateway.service_journals import ReadOnlyJournalGateway
from sqlalchemy.ext.asyncio import async_sessionmaker
from temporalio.api.enums.v1 import TaskQueueType
from temporalio.api.taskqueue.v1 import TaskQueue
from temporalio.api.workflowservice.v1 import DescribeTaskQueueRequest
from temporalio.client import Client, WorkflowFailureError
from temporalio.common import WorkflowIDConflictPolicy, WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError

from gridcrew_api.authentication import AuthenticationRuntime, AuthenticationService
from gridcrew_api.connector_target_configuration import load_connector_targets
from gridcrew_api.document_sources import DocumentSourceService
from gridcrew_api.errors import GridCrewError
from gridcrew_api.evaluation_reads import _evaluation_result_reader
from gridcrew_api.evaluation_start_admission import require_evaluation_dispatch
from gridcrew_api.execution_inspector import WorkflowQueryObservation, inspect_execution
from gridcrew_api.registry_catalog import server_deployment_catalog
from gridcrew_api.registry_diagnostic_authority import RegistryDiagnosticAuthority
from gridcrew_api.schedule_inspector import inspect_schedule_sync

logger = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class _PreparedSupplement:
    target: EvaluationRunSnapshot
    selection: EvaluationSupplement
    permissions: AuthorizationSnapshot
    expires_at: float


class ApiRuntime(Protocol):
    access_control: AccessControlService
    audit: AuditService
    artifacts: ArtifactService
    observability: ObservabilityRuntime
    authentication: AuthenticationRuntime
    authorization: AuthorizationService
    execution: ExecutionFactService
    identity: IdentityService
    platform: PlatformService
    schedules: ScheduleService
    tasks: TaskService
    model_calls: TaskModelCallService
    task_commands: TaskCommandService
    workforce: WorkforceService
    position_blueprints: PlatformPositionService
    assembly_drafts: AssemblyDraftService
    knowledge: KnowledgeService
    connector_environments: ConnectorEnvironmentService
    registry: RegistryService
    runtime_policies: RuntimePolicyService
    document_source_gateway: ReadOnlyDocumentGateway
    document_sources: DocumentSourceService
    prior_fault_observations: PriorFaultObservationService
    source_registrations: SourceRegistrationService
    source_intents: SourceIntentService
    evaluation_datasets: EvaluationDatasetService
    evaluation_suites: EvaluationSuiteService
    evaluation_candidate_plans: CandidateEvaluationPlanService
    evaluation_case_inputs: EvaluationCaseInputRegistrar
    evaluation_run_queries: EvaluationRunQueryService
    model_budget_enrollment: ModelBudgetEnrollmentService

    async def evaluation_read_queries(self) -> EvaluationQueryService: ...

    async def inspect_schedule(self, record: ScheduleRecord) -> ScheduleSyncView: ...

    async def inspect_execution(
        self, record: WorkflowExecutionRecord
    ) -> WorkflowQueryObservation: ...

    async def dependencies(self) -> Sequence[DependencyStatus]: ...

    async def execute_smoke(
        self, request: SmokeRequest, *, correlation_id: str, trace_id: str
    ) -> SmokeWorkflowResult: ...

    async def query_observability_metrics(self) -> tuple[PrometheusSample, ...]: ...

    async def close(self) -> None: ...


class InfrastructureRuntime:
    _usage_based = False

    def __init__(
        self,
        settings: Settings,
        *,
        historical_counters: HistoricalChatCounters | None = None,
    ) -> None:
        self._configure(settings, historical_counters=historical_counters, usage_based=False)

    def _configure(
        self,
        settings: Settings,
        *,
        historical_counters: HistoricalChatCounters | None,
        usage_based: bool,
    ) -> None:
        self.settings = settings
        self._usage_based = usage_based is True
        self._evaluation_rules = (
            partial(pinned_evaluation_rules, usage_based=True)
            if self._usage_based
            else pinned_evaluation_rules
        )
        # Private, server-owned local assets. No credentials or execution permit.
        self._historical_counters = historical_counters
        connector_targets = load_connector_targets(settings.connector_target_manifest_path)
        source_credentials = SyntheticConnectorCredentials(connector_targets)
        self.observability = configure_observability(settings)
        self.engine = create_database_engine(settings)
        self.authentication = AuthenticationService(
            settings, AuthenticationStore.from_engine(self.engine)
        )
        self.authorization = AuthorizationService(
            SqlAuthorizationReader.from_engine(self.engine),
            SqlSecurityAuditWriter.from_engine(self.engine),
        )
        self.platform = PlatformService(
            self.authorization,
            SqlPlatformStore.from_engine(self.engine),
        )
        self.identity = IdentityService(
            self.authorization,
            SqlIdentityStore.from_engine(self.engine),
        )
        self.access_control = AccessControlService(
            self.authorization,
            SqlAccessControlStore.from_engine(self.engine),
        )
        self.audit = AuditService(
            self.authorization,
            SqlAuditStore.from_engine(self.engine),
        )
        self.workforce = WorkforceService(
            self.authorization,
            SqlWorkforceStore.from_engine(self.engine),
        )
        self.position_blueprints = PlatformPositionService(
            self.authorization, SqlPlatformPositionStore.from_engine(self.engine)
        )
        self.registry = RegistryService(
            self.authorization,
            SqlRegistryStore.from_engine(self.engine),
            server_deployment_catalog(),
        )
        self.runtime_policies = RuntimePolicyService(
            self.authorization, SqlRuntimePolicyStore.from_engine(self.engine)
        )
        self.knowledge = KnowledgeService(
            self.authorization, SqlKnowledgeStore.from_engine(self.engine)
        )
        self.connector_environments = ConnectorEnvironmentService(
            self.authorization,
            SqlConnectorEnvironmentStore.from_engine(self.engine),
            self.registry,
            connector_targets,
        )
        source_authority = RegistryDiagnosticAuthority(
            self.authorization, self.registry, self.connector_environments
        )
        self.document_source_gateway = ReadOnlyDocumentGateway(
            source_authority,
            source_credentials,
        )
        self.document_sources = DocumentSourceService(
            source_authority,
            self.document_source_gateway,
            SqlSourceReadStore.from_engine(self.engine),
            self.connector_environments,
        )
        self.assembly_drafts = AssemblyDraftService(
            self.authorization,
            SqlAssemblyDraftStore.from_engine(self.engine),
            self.registry,
            self.runtime_policies,
            server_deployment_catalog(),
            self.knowledge,
            self.connector_environments,
        )
        self.execution = ExecutionFactService(
            self.authorization,
            SqlExecutionFactStore.from_engine(self.engine),
            environment=settings.env.value,
            deployment_catalog=server_deployment_catalog(),
            assembly_reader=self.assembly_drafts,
        )
        self.tasks = TaskService(
            self.authorization,
            SqlTaskStore.from_engine(self.engine),
            environment=settings.env.value,
        )
        self.model_calls = TaskModelCallService(
            self.authorization, self.tasks, SqlTaskModelCallStore.from_engine(self.engine)
        )
        self.schedules = ScheduleService(
            self.authorization,
            SqlScheduleStore.from_engine(self.engine),
            SqlTaskStore.from_engine(self.engine),
            environment=settings.env.value,
            formal=compose_schedule_controls(
                self.engine,
                self.authorization,
                server_deployment_catalog(),
                environment=settings.env.value,
            ),
        )
        self.database_probe = DatabaseProbe(self.engine)
        self.object_store = S3ObjectStore(settings)
        self.artifacts = ArtifactService(
            self.authorization,
            SqlArtifactStore.from_engine(self.engine),
            self.object_store,
            environment=settings.env.value,
            max_upload_bytes=settings.artifact_max_upload_bytes,
        )
        self.task_commands = TaskCommandService(
            self.authorization,
            SqlTaskStore.from_engine(self.engine),
            SqlTaskCommandStore.from_engine(self.engine),
            input_values=CheckedTaskAgentInputValues(
                self.registry,
                self.artifacts,
                deployed_agent_contracts(),
                server_deployment_catalog(),
                source=SqlTaskInputValueSource.from_engine(self.engine),
            ),
            approval_reviews=SqlTaskApprovalReviews(
                async_sessionmaker(self.engine, expire_on_commit=False),
                self.authorization,
                self.registry,
            ),
            publication_recovery=SqlTaskPublicationRecovery(
                async_sessionmaker(self.engine, expire_on_commit=False), self.authorization
            ),
        )
        self.source_registrations = SourceRegistrationService(
            self.authorization,
            self.document_sources,
            self.artifacts,
            SqlSourceRegistrationStore.from_engine(self.engine),
        )
        self.source_intents = SourceIntentService(
            self.authorization,
            self.document_sources,
            self.platform,
            self.artifacts,
            self.source_registrations,
            SqlSourceIntentStore.from_engine(self.engine),
        )
        self.evaluation_datasets = EvaluationDatasetService(
            self.authorization,
            self.platform,
            EvaluationSourceReader(
                SqlEvaluationSourceProofStore.from_engine(self.engine),
                self.artifacts,
                self.connector_environments,
            ),
            SqlEvaluationDatasetStore.from_engine(self.engine),
        )
        self.evaluation_suites = EvaluationSuiteService(
            self.authorization,
            self.platform,
            self.evaluation_datasets,
            self.runtime_policies,
            self.connector_environments,
            SqlEvaluationSourceProofStore.from_engine(self.engine),
            SqlEvaluationSuiteStore.from_engine(self.engine),
            current_rules=self._evaluation_rules,
        )
        self.prior_fault_observations = PriorFaultObservationService(
            GatewayPriorFaultSource(
                source_authority,
                self.authorization,
                self.connector_environments,
                source_credentials,
            ),
            SqlPriorFaultStore.from_engine(self.engine),
            self.artifacts,
            self.evaluation_datasets,
        )
        self.evaluation_candidate_plans = CandidateEvaluationPlanService(
            self.assembly_drafts,
            self.evaluation_suites,
            self.platform,
            SqlCandidateEvaluationInspector.from_engine(
                self.engine, SqlExecutionFactStore.from_engine(self.engine)
            ),
            environment=settings.env.value,
            current_rules=self._evaluation_rules,
        )
        case_inputs = SqlEvaluationCaseInputs.from_engine(self.engine)
        self.evaluation_case_inputs = EvaluationCaseInputRegistrar(
            self.authorization,
            self.evaluation_datasets,
            self.artifacts,
            case_inputs,
            prior_fault_inputs=self.prior_fault_observations,
        )
        self.model_budget_enrollment = ModelBudgetEnrollmentService(
            self.authorization,
            SqlModelBudgetEnrollmentStore.from_engine(self.engine),
            environment=settings.env.value,
        )
        self.evaluation_run_authority = EvaluationRunAuthorizer(
            self.authorization,
            self.assembly_drafts,
            self.evaluation_candidate_plans,
            self.evaluation_suites,
            self.evaluation_datasets,
            self.platform,
            self.execution,
            SqlEvaluationActorReader.from_engine(self.engine),
            case_inputs,
            self.artifacts,
            TaskHumanAssignmentValidator(self.authorization, self.identity),
            prior_fault_inputs=self.prior_fault_observations,
        )
        self._prepared_supplement: _PreparedSupplement | None = None
        # Public creation requires current native/model/funding admission inside the
        # existing assignment transaction. Replays only recover their original receipt.
        self.privacy_runtime_openings = ProtectedRuntimeOpenings(
            SqlRuntimeOpeningIndex(async_sessionmaker(self.engine, expire_on_commit=False)),
            self.artifacts,
        )
        self.evaluation_runs = SqlEvaluationRunStore.from_engine(
            self.engine,
            self.evaluation_run_authority,
            EvaluationJournalOpeningService(
                GatewayEvaluationJournalReader(
                    ReadOnlyJournalGateway(source_authority, source_credentials),
                    self.connector_environments,
                ),
                self.artifacts,
            ),
            admission=lambda session, source: require_evaluation_dispatch(self, session, source),
            privacy_openings=EvaluationPrivacyOpeningService(
                self.artifacts, runtime=self.privacy_runtime_openings
            ),
            supplement_verifier=self._prepare_evaluation_supplement,
        )
        self.evaluation_run_queries = EvaluationRunQueryService(
            self.authorization, self.tasks, SqlEvaluationRunQueries.from_engine(self.engine)
        )
        self.object_store_probe = ObjectStoreProbe(self.object_store)
        self.temporal_client: Client | None = None
        self.evaluation_case_sources: EvaluationCaseNativeSourceService | None = None

    async def initialize(self) -> None:
        if self.settings.env is not Environment.PRODUCTION:
            try:
                await asyncio.to_thread(self.object_store.ensure_bucket)
            except Exception as error:
                logger.warning(
                    "object_store_bucket_initialization_failed",
                    error_type=type(error).__name__,
                )
        await self._connect_temporal()

    async def _connect_temporal(self) -> None:
        api_key = (
            self.settings.temporal_api_key.get_secret_value()
            if self.settings.temporal_api_key
            else None
        )
        try:
            client = await asyncio.wait_for(
                Client.connect(
                    self.settings.temporal_address,
                    runtime=safe_temporal_runtime(),
                    namespace=self.settings.temporal_namespace,
                    api_key=api_key,
                    tls=True if api_key else False,
                    data_converter=DATA_CONVERTER,
                    interceptors=[GridCrewTracingInterceptor(self.observability.tracer)],
                ),
                timeout=3,
            )
            if self.artifacts._privacy_operations is not None:
                self.artifacts._privacy_operations.runtime_client_identity(
                    client.identity, client.namespace
                )
            self.temporal_client = client
            self.evaluation_case_sources = EvaluationCaseNativeSourceService(
                self.evaluation_run_queries,
                self.tasks,
                TemporalEvaluationHistoryReader(client),
                approvals=SqlTaskCommandStore.from_engine(self.engine),
            )
        except Exception:
            self.temporal_client = None
            self.evaluation_case_sources = None

    async def inspect_schedule(self, record: ScheduleRecord) -> ScheduleSyncView:
        if self.temporal_client is None:
            await self._connect_temporal()
        return await inspect_schedule_sync(record, self.temporal_client)

    async def evaluation_read_queries(self) -> EvaluationQueryService:
        if self.temporal_client is None:
            await self._connect_temporal()
        client = self.temporal_client
        return EvaluationQueryService(
            self.evaluation_run_queries,
            self.assembly_drafts,
            _evaluation_result_reader(
                self, client, counters=self._historical_counters, usage_based=self._usage_based
            )
            if client is not None
            else None,
            SqlEvaluationReadCatalog.from_engine(self.engine),
            TemporalEvaluationCollectionObserver(client) if client is not None else None,
        )

    async def _prepare_evaluation_supplement(
        self,
        subject: AuthorizationSubject,
        target: EvaluationRunSnapshot,
        sources: tuple[EvaluationSourceWindow, ...],
    ) -> EvaluationSupplement:
        queries = await self.evaluation_read_queries()
        results = queries._results()
        if target.run_id not in FILE_RELEASE_SUPPLEMENTS:
            return await results.prepare_supplement(subject, target, sources)
        staged = self._prepared_supplement
        if (
            staged is None
            or monotonic() >= staged.expires_at
            or staged.target != target
            or staged.selection.sources != sources
        ):
            raise InvalidMutation("Complete the exact archive preflight before the Run opens")
        current = await results._adjudications._permissions(subject)
        original = staged.permissions.context
        context = replace(
            current.context,
            correlation_id=original.correlation_id,
            trace_id=original.trace_id,
            trace_parent=original.trace_parent,
        )
        if replace(current, context=context) != staged.permissions:
            raise InvalidMutation("Archive reader permissions changed before registration")
        return staged.selection

    async def prepare_owned_evaluation_supplement(
        self,
        subject: AuthorizationSubject,
        target: EvaluationRunSnapshot,
        sources: tuple[EvaluationSourceWindow, ...],
    ) -> EvaluationSupplement:
        """Read prior windows before the new owner's native capture starts."""
        if target.run_id not in FILE_RELEASE_SUPPLEMENTS or self._prepared_supplement is not None:
            raise InvalidMutation("One archive preflight is allowed for the approved owned Run")
        results = (await self.evaluation_read_queries())._results()
        permissions = await results._adjudications._permissions(subject)
        selection = await results.prepare_supplement(subject, target, sources)
        if (
            selection.sources != sources
            or permissions != await results._adjudications._permissions(subject)
        ):
            raise InvalidMutation("Archive sources or permissions changed during preparation")
        self._prepared_supplement = _PreparedSupplement(
            target, selection, permissions, monotonic() + 600
        )
        return selection

    async def inspect_execution(self, record: WorkflowExecutionRecord) -> WorkflowQueryObservation:
        if self.temporal_client is None:
            await self._connect_temporal()
        return await inspect_execution(record, self.temporal_client)

    async def dependencies(self) -> Sequence[DependencyStatus]:
        database_result, object_store_result = await asyncio.gather(
            self.database_probe.check(),
            asyncio.to_thread(self.object_store_probe.check),
        )
        temporal = await self._temporal_status()
        workers = await self._worker_statuses()
        return [
            DependencyStatus(
                name=DependencyName.POSTGRESQL,
                status=ServiceStatus.OK if database_result.available else ServiceStatus.UNAVAILABLE,
                latency_ms=database_result.latency_ms,
                message=database_result.message,
            ),
            temporal,
            DependencyStatus(
                name=DependencyName.S3,
                status=(
                    ServiceStatus.OK if object_store_result.available else ServiceStatus.UNAVAILABLE
                ),
                latency_ms=object_store_result.latency_ms,
                message=object_store_result.message,
            ),
            DependencyStatus(
                name=DependencyName.OTEL,
                status=ServiceStatus.OK,
                message="OTLP exporter configured",
            ),
            *workers,
        ]

    async def _temporal_status(self) -> DependencyStatus:
        if self.temporal_client is None:
            await self._connect_temporal()
        if self.temporal_client is None:
            return DependencyStatus(
                name=DependencyName.TEMPORAL,
                status=ServiceStatus.UNAVAILABLE,
                message="connection failed",
            )
        try:
            await asyncio.wait_for(self.temporal_client.service_client.check_health(), timeout=3)
        except Exception:
            return DependencyStatus(
                name=DependencyName.TEMPORAL,
                status=ServiceStatus.UNAVAILABLE,
                message="health check failed",
            )
        return DependencyStatus(name=DependencyName.TEMPORAL, status=ServiceStatus.OK)

    async def _worker_statuses(self) -> list[DependencyStatus]:
        if self.temporal_client is None:
            return _unavailable_worker_statuses()
        queue_groups: tuple[tuple[DependencyName, WorkerRole], ...] = (
            (DependencyName.WORKER_AGENT, "agent"),
            (DependencyName.WORKER_TOOL, "tool"),
            (DependencyName.WORKER_ARTIFACT, "artifact"),
        )
        client = self.temporal_client

        async def queue_ready(
            task_queue: str, kind: TaskQueueType.ValueType, role: WorkerRole
        ) -> bool:
            try:
                response = await asyncio.wait_for(
                    client.workflow_service.describe_task_queue(
                        DescribeTaskQueueRequest(
                            namespace=self.settings.temporal_namespace,
                            task_queue=TaskQueue(name=task_queue),
                            task_queue_type=kind,
                        )
                    ),
                    timeout=3,
                )
                return has_profiled_native_poller(
                    response, self.settings.runtime_profile, role, usage_based=self._usage_based
                )
            except Exception:
                return False

        async def worker_status(name: DependencyName, role: WorkerRole) -> DependencyStatus:
            queues = required_worker_queues(self.settings.runtime_profile, role)
            ready = all(
                await asyncio.gather(*(queue_ready(queue, kind, role) for queue, kind in queues))
            )
            return DependencyStatus(
                name=name,
                status=ServiceStatus.OK if ready else ServiceStatus.UNAVAILABLE,
                message=None if ready else "required runtime task queue has no recent poller",
            )

        # Every required queue/type is read concurrently under its RPC deadline.
        return list(await asyncio.gather(*(worker_status(*group) for group in queue_groups)))

    async def execute_smoke(
        self, request: SmokeRequest, *, correlation_id: str, trace_id: str
    ) -> SmokeWorkflowResult:
        if self.temporal_client is None:
            await self._connect_temporal()
        if self.temporal_client is None:
            raise GridCrewError(
                "GC-TEMPORAL-UNAVAILABLE",
                "Temporal is unavailable",
                status_code=503,
            )
        workflow_id = f"gridcrew-smoke-{request.request_id}"
        workflow_input = SmokeWorkflowInput(
            request_id=str(request.request_id),
            correlation_id=correlation_id,
            trace_id=trace_id,
            environment=self.settings.env.value,
            fail_tool_attempts=request.fail_tool_attempts,
        )
        try:
            handle = await self.temporal_client.start_workflow(
                GridCrewPlatformSmokeWorkflow.run,
                workflow_input,
                id=workflow_id,
                task_queue=AGENT_TASK_QUEUE,
                execution_timeout=timedelta(minutes=2),
                task_timeout=timedelta(seconds=10),
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
                id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
            )
        except WorkflowAlreadyStartedError:
            handle = self.temporal_client.get_workflow_handle_for(
                GridCrewPlatformSmokeWorkflow.run,
                workflow_id,
            )
        try:
            result = await asyncio.wait_for(handle.result(), timeout=90)
        except TimeoutError as error:
            raise GridCrewError(
                "GC-TEMPORAL-TIMEOUT",
                "Temporal smoke workflow did not finish in time",
                status_code=504,
                details={"workflow_id": workflow_id},
            ) from error
        except WorkflowFailureError as error:
            raise GridCrewError(
                "GC-TEMPORAL-WORKFLOW-FAILED",
                "Temporal smoke workflow failed",
                status_code=502,
                details={"workflow_id": workflow_id},
            ) from error
        return result

    async def query_observability_metrics(self) -> tuple[PrometheusSample, ...]:
        try:
            return await asyncio.to_thread(
                query_gridcrew_metrics,
                self.settings.otel_prometheus_metrics_url,
            )
        except Exception as error:
            raise GridCrewError(
                "GC-OBSERVABILITY-UNAVAILABLE",
                "The metrics query endpoint is unavailable",
                status_code=503,
            ) from error

    async def close(self) -> None:
        await self.authentication.close()
        await self.engine.dispose()
        self.observability.shutdown()


async def create_runtime(
    settings: Settings, *, historical_counters: HistoricalChatCounters | None = None
) -> InfrastructureRuntime:
    runtime = InfrastructureRuntime(settings, historical_counters=historical_counters)
    await runtime.initialize()
    return runtime


def _unavailable_worker_statuses() -> list[DependencyStatus]:
    return [
        DependencyStatus(
            name=name,
            status=ServiceStatus.UNAVAILABLE,
            message="Temporal unavailable",
        )
        for name in (
            DependencyName.WORKER_AGENT,
            DependencyName.WORKER_TOOL,
            DependencyName.WORKER_ARTIFACT,
        )
    ]
