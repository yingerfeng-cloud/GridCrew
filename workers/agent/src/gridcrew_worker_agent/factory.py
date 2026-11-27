"""Persistent cognition composition; trusted server bindings are required, never inferred.

Constructing this graph does not load credentials, grant IAM, create accounts or send HTTP.
Exact chat token counting and charge verification remain mandatory deployment assets.
"""

from dataclasses import dataclass, field
from functools import partial
from importlib.resources import files

from gridcrew_agent_runtime.cognition import BoundedCognitiveRuntime
from gridcrew_application import (
    ArtifactService,
    AuthorizationService,
    AuthorizationSubject,
    ExecutionFactService,
    PlatformService,
    TaskService,
)
from gridcrew_application.agent_decisions import AgentDecisionChecker
from gridcrew_application.authorization import AuthenticationMethod
from gridcrew_application.connector_environments import ConnectorEnvironmentService
from gridcrew_application.connector_targets import ConnectorTargetCatalog
from gridcrew_application.evaluation_input_rechecks import HistoricalChatCounters
from gridcrew_application.evaluation_sources import EvaluationSourceReader
from gridcrew_application.model_budget_observation import ModelBudgetObservation
from gridcrew_application.model_invocation import JournaledModelGateway
from gridcrew_application.model_messages import (
    CompiledModelOutput,
    ModelMessageComposer,
    ModelMessageTokenCounter,
)
from gridcrew_application.model_sending import JournaledModelSender
from gridcrew_application.registry import RegistryService
from gridcrew_application.runtime_policies import RuntimePolicyService
from gridcrew_application.task_input_values import CheckedTaskAgentInputValues
from gridcrew_config import Settings
from gridcrew_config.model_targets import ModelTargetInventory
from gridcrew_contracts.model_first_business import FormalFirstBusinessApproval
from gridcrew_domain import ActorType
from gridcrew_model_gateway.http_transport import HttpModelTransport, encode_chat_payload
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
from gridcrew_observability.model import ModelTelemetry, observe_model_timeout
from gridcrew_persistence import (
    SqlArtifactStore,
    SqlAuthorizationReader,
    SqlExecutionFactStore,
    SqlPlatformStore,
    SqlSecurityAuditWriter,
    SqlTaskStore,
)
from gridcrew_persistence.agent_decision_evidence import SqlAgentDecisionEvidence
from gridcrew_persistence.connector_environments import SqlConnectorEnvironmentStore
from gridcrew_persistence.evaluation_sources import SqlEvaluationSourceProofStore
from gridcrew_persistence.model_authorizations import SqlModelSendAuthorizations
from gridcrew_persistence.model_budget import SqlModelBudgetLedger
from gridcrew_persistence.model_budget_accounts import SqlBoundModelBudgetAccounts
from gridcrew_persistence.model_budget_admission import (
    BudgetChargeVerification,
    SqlTaskModelBudgetAdmission,
)
from gridcrew_persistence.model_call_authority import SqlModelCallAuthority
from gridcrew_persistence.model_calls import SqlModelCallJournal
from gridcrew_persistence.model_charges import SqlModelChargeVerification
from gridcrew_persistence.model_cost_collection import SqlClosedTaskTestCosts
from gridcrew_persistence.model_execution import SqlTaskExecutionProof, SqlTaskInputExecutionProof
from gridcrew_persistence.model_input_evidence import SqlModelInputEnvelopes
from gridcrew_persistence.model_input_exports import SqlModelInputExportProof
from gridcrew_persistence.model_invocation import SqlModelInvocationStore
from gridcrew_persistence.model_observations import SqlModelTransportObservations
from gridcrew_persistence.model_preparation import (
    SqlEstimatedModelCallPreparer,
    SqlModelCallPreparer,
)
from gridcrew_persistence.model_preparation_profiles import (
    SqlVersionedModelCallPreparer,
    SqlVersionedModelSendPreparer,
)
from gridcrew_persistence.model_reference_quotes import SqlModelReferenceQuotes
from gridcrew_persistence.model_repairs import SqlModelRepairs
from gridcrew_persistence.model_send_preparation import (
    SqlEstimatedModelSendPreparer,
    SqlModelSendPreparer,
)
from gridcrew_persistence.model_targets import SqlModelTargetProof
from gridcrew_persistence.model_task_usage import SqlModelTaskUsageLimits
from gridcrew_persistence.model_test_costs import SqlModelTestCosts
from gridcrew_persistence.model_usage import SqlModelUsageEstimates
from gridcrew_persistence.prior_fault_readers import prior_fault_reader_from_engine
from gridcrew_persistence.registry import SqlRegistryStore
from gridcrew_persistence.runtime_policies import SqlRuntimePolicyStore
from gridcrew_persistence.task_agent_cognition import SqlTaskAgentCognitionJournal
from gridcrew_persistence.task_input_revisions import SqlTaskInputRevisionReader
from gridcrew_persistence.task_input_value_sources import SqlTaskInputValueSource
from gridcrew_temporal_workflows.model_execution import TemporalModelExecutionVerifier
from gridcrew_tool_gateway.agent_contracts import deployed_agent_contracts
from gridcrew_tool_gateway.deployment_catalog import packaged_deployment_catalog
from gridcrew_tool_gateway.prior_fault_sources import GatewayPriorFaultSource
from gridcrew_tool_gateway.registry_diagnostic_authority import RegistryDiagnosticAuthority
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from temporalio.client import Client

from gridcrew_worker_agent.cognition import CognitiveActivities
from gridcrew_worker_agent.model_admission_recovery import (
    RestartTolerantModelExecutionVerifier,
    RestartTolerantRemainingModelExecutionVerifier,
)
from gridcrew_worker_agent.model_connections import WorkerHttpModelTransport
from gridcrew_worker_agent.model_telemetry import ObservedModelTransport


@dataclass(frozen=True, slots=True, repr=False)
class CognitiveBindings:
    """Process-owned configuration, outside any client/model command or Workflow payload.

    The collector still needs current scoped IAM on every evidence write/read. Supplying
    bindings enables composition, not authorization or proof that the deployment is ready.
    """

    collector: AuthorizationSubject
    inventory: ModelTargetInventory = field(repr=False)
    counter: ModelMessageTokenCounter = field(repr=False)
    # None selects the built-in confirmed-account-statement verifier, never an estimate.
    charges: BudgetChargeVerification | None = field(repr=False)
    connector_targets: ConnectorTargetCatalog = field(repr=False)
    historical_counters: HistoricalChatCounters | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if (
            self.collector.tenant_id != self.inventory.tenant_id
            or self.collector.principal_id.int == 0
            or self.collector.actor_type is not ActorType.SERVICE
            or self.collector.authentication_method is not AuthenticationMethod.TRUSTED_SYSTEM
        ):
            raise ValueError("Cognition requires a tenant-bound trusted service collector")
        if any(value is None for value in (self.counter, self.connector_targets)):
            raise ValueError("Cognition deployment assets must be explicit")


def cognitive_activities(
    settings: Settings,
    engine: AsyncEngine,
    client: Client,
    bindings: CognitiveBindings,
    telemetry: ModelTelemetry | None = None,
    *,
    budget_observation: ModelBudgetObservation | None = None,
) -> CognitiveActivities:
    # The registered entry selects the original complete-count path. The proposed
    # reference composition has its own disabled, unregistered entry.
    return _compose_cognitive_activities(
        settings, engine, client, bindings, telemetry, budget_observation=budget_observation
    )


def _compose_cognitive_activities(
    settings: Settings,
    engine: AsyncEngine,
    client: Client,
    bindings: CognitiveBindings,
    telemetry: ModelTelemetry | None = None,
    *,
    budget_observation: ModelBudgetObservation | None = None,
    reference_inputs: bool = False,
) -> CognitiveActivities:
    if type(reference_inputs) is not bool:
        raise ValueError("Cognition composition requires an explicit profile")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    authorization = AuthorizationService(
        SqlAuthorizationReader.from_engine(engine), SqlSecurityAuditWriter.from_engine(engine)
    )
    deployment = packaged_deployment_catalog(files("gridcrew_temporal_workflows"))
    execution = ExecutionFactService(
        authorization,
        SqlExecutionFactStore.from_engine(engine),
        environment=settings.env.value,
        deployment_catalog=deployment,
    )
    policies = RuntimePolicyService(authorization, SqlRuntimePolicyStore.from_engine(engine))
    blobs = S3ObjectStore(settings)
    artifacts = ArtifactService(
        authorization,
        SqlArtifactStore.from_engine(engine),
        blobs,
        environment=settings.env.value,
        max_upload_bytes=settings.artifact_max_upload_bytes,
    )
    registry = RegistryService(authorization, SqlRegistryStore.from_engine(engine), deployment)
    environments = ConnectorEnvironmentService(
        authorization,
        SqlConnectorEnvironmentStore.from_engine(engine),
        registry,
        bindings.connector_targets,
    )
    platform = PlatformService(authorization, SqlPlatformStore.from_engine(engine))
    prior_faults = prior_fault_reader_from_engine(
        engine,
        GatewayPriorFaultSource(
            RegistryDiagnosticAuthority(authorization, registry, environments),
            authorization,
            environments,
        ),
        authorization,
        artifacts,
        platform,
        environments,
    )
    export = SqlModelInputExportProof(
        authorization,
        policies,
        artifacts,
        platform,
        EvaluationSourceReader(
            SqlEvaluationSourceProofStore.from_engine(engine), artifacts, environments
        ),
        prior_fault_inputs=prior_faults,
    )
    revisions = SqlTaskInputRevisionReader(
        authorization,
        CheckedTaskAgentInputValues(
            registry,
            artifacts,
            deployed_agent_contracts(),
            deployment,
            source=SqlTaskInputValueSource.from_engine(engine),
        ),
        export,
    )
    references = (
        SqlModelReferenceQuotes(
            authorization, bindings.collector, FrozenPublicModelPrices(), enabled=True
        )
        if reference_inputs
        else None
    )
    observations = SqlModelTransportObservations(
        sessions,
        authorization,
        bindings.collector,
        blobs,
        normalize_transport_receipt,
        environment=settings.env.value,
        usage_factory=partial(
            SqlModelUsageEstimates, estimated_inputs_enabled=True, references=references
        )
        if reference_inputs
        else SqlModelUsageEstimates,
        rejection_classifier=is_unaccepted_model_request,
    )
    admission = SqlTaskModelBudgetAdmission(
        authorization,
        execution,
        policies,
        SqlBoundModelBudgetAccounts(),
        bindings.charges
        if bindings.charges is not None
        else SqlModelChargeVerification(observations, artifacts),
    )
    test_costs = None
    if reference_inputs:
        assert isinstance(observations._usage, SqlModelUsageEstimates)
        test_costs = SqlModelTestCosts(observations._usage, enabled=True)
    usage_limits = (
        SqlModelTaskUsageLimits(observations, enabled=True, test_costs=test_costs)
        if reference_inputs
        else None
    )
    ledger = SqlModelBudgetLedger(
        sessions, admission, observation=budget_observation, test_costs=test_costs
    )
    native: TemporalModelExecutionVerifier
    if reference_inputs:
        native = RestartTolerantRemainingModelExecutionVerifier(client)
    else:
        native = RestartTolerantModelExecutionVerifier(client)
    execution_proof = SqlTaskExecutionProof(native)
    checker = AgentDecisionChecker(
        registry, policies, artifacts, native, deployed_agent_contracts(), deployment
    )
    outputs = (checker.validator, checker.semantic_validator, checker.native_argument_validator)
    composer = ModelMessageComposer(
        tuple(CompiledModelOutput(output.contract, output.schema_bytes) for output in outputs),
        agent_capabilities=deployed_agent_contracts(),
    )
    reference_composer = (
        ModelMessageComposer(
            tuple(CompiledModelOutput(output.contract, output.schema_bytes) for output in outputs),
            agent_capabilities=deployed_agent_contracts(),
            compact_schema_annotations=True,
            governance_profile="gridcrew.model.trusted-governance.v30",
        )
        if reference_inputs
        else None
    )
    formal_opening = None
    if settings.m3_formal_first_business_approval:
        if settings.env != "development" or not reference_inputs:
            raise ValueError("Formal first use requires the controlled M3 development deployment")
        formal_opening = FormalFirstBusinessApproval.model_validate_json(
            settings.m3_formal_first_business_approval
        )
    targets = SqlModelTargetProof(
        bindings.inventory,
        estimated_inputs_enabled=reference_inputs,
        references=references,
        formal_opening=formal_opening,
    )
    authority = SqlModelCallAuthority(
        admission,
        artifacts,
        execution_proof,
        export,
        targets,
        observations,
        tuple(output.contract for output in outputs),
        revisions=revisions,
    )
    counted_preparation = SqlModelCallPreparer(
        sessions,
        SqlTaskInputExecutionProof(native),
        admission,
        ledger,
        targets,
        artifacts,
        export,
        policies,
        composer,
        bindings.counter,
        revisions=revisions,
    )
    preparation = (
        SqlVersionedModelCallPreparer(
            counted_preparation,
            SqlEstimatedModelCallPreparer(
                counted_preparation,
                VisibleChatInputEstimator(),
                enabled=True,
                composer=reference_composer,
            ),
            enabled=True,
        )
        if reference_inputs
        else counted_preparation
    )
    counted_send_preparation = SqlModelSendPreparer(
        sessions,
        authority,
        artifacts,
        export,
        policies,
        bindings.inventory,
        composer,
        bindings.counter,
        revisions=revisions,
    )
    send_preparation = (
        SqlVersionedModelSendPreparer(
            counted_send_preparation,
            SqlEstimatedModelSendPreparer(
                counted_send_preparation,
                VisibleChatInputEstimator(),
                enabled=True,
                composer=reference_composer,
            ),
            enabled=True,
        )
        if reference_inputs
        else counted_send_preparation
    )
    inputs = SqlModelInputEnvelopes(
        sessions,
        authority,
        authorization,
        bindings.collector,
        send_preparation,
        blobs,
        encode_chat_payload,
        bindings.counter,
        environment=settings.env.value,
        historical_counters=bindings.historical_counters,
        estimated_inputs_enabled=reference_inputs,
        estimated_encoder=partial(encode_estimated_chat_payload, enabled=True)
        if reference_inputs
        else None,
        input_estimator=VisibleChatInputEstimator() if reference_inputs else None,
    )
    decisions = SqlAgentDecisionEvidence(
        sessions,
        admission,
        execution_proof,
        authorization,
        bindings.collector,
        checker,
        observations,
        inputs,
        ModelCandidateDecoder(),
        blobs,
        environment=settings.env.value,
        estimated_inputs_enabled=reference_inputs,
        usage_limits=usage_limits,
    )
    decisions.configure_repairs(
        lambda source: SqlModelRepairs(source, inputs, authorization, bindings.collector)
    )
    repairs = decisions._repairs
    assert repairs is not None
    send_preparation.configure_repairs(repairs)
    journal = SqlModelCallJournal(
        sessions,
        authority,
        inputs=inputs,
        repairs=repairs,
        authorizations=SqlModelSendAuthorizations(
            authorization, bindings.collector, blobs, environment=settings.env.value
        ),
        usage_limits=usage_limits,
    )
    proxy_url = bindings.inventory.openai_proxy_url
    transport: HttpModelTransport
    if proxy_url is not None:
        transport = WorkerHttpModelTransport(
            estimated_inputs_enabled=reference_inputs,
            openai_proxy_url=proxy_url,
            observer=observe_model_timeout if telemetry is not None else None,
        )
    elif telemetry is not None:
        transport = HttpModelTransport(
            estimated_inputs_enabled=reference_inputs,
            observer=observe_model_timeout,
        )
    else:
        transport = (
            HttpModelTransport(estimated_inputs_enabled=True)
            if reference_inputs
            else HttpModelTransport()
        )
    gateway = JournaledModelGateway(
        SqlModelInvocationStore(
            sessions,
            authority,
            journal,
            observations,
            repairs,
            usage_limits=usage_limits,
            repair_windows=execution_proof,
        ),
        JournaledModelSender(
            send_preparation,
            journal,
            ObservedModelTransport(transport, telemetry) if telemetry is not None else transport,
            observations,
            inputs,
        ),
    )
    return CognitiveActivities(
        BoundedCognitiveRuntime(gateway, decisions, repairs=gateway),
        preparation,
        journal=SqlTaskAgentCognitionJournal(sessions, authority, native),
        closed_task_costs=SqlClosedTaskTestCosts(
            sessions,
            authorization,
            TaskService(
                authorization, SqlTaskStore.from_engine(engine), environment=settings.env.value
            ),
            ledger,
            enabled=True,
        )
        if reference_inputs
        else None,
        close_transport=(
            transport.aclose if isinstance(transport, WorkerHttpModelTransport) else None
        ),
    )
