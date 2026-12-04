"""Process-owned decision revalidation without target credentials or model send services."""

from collections.abc import Callable
from dataclasses import dataclass

from gridcrew_application import (
    ArtifactService,
    AuthenticationMethod,
    AuthorizationService,
    AuthorizationSubject,
    ExecutionFactService,
)
from gridcrew_application.agent_decisions import AgentCapabilityContract, AgentDecisionChecker
from gridcrew_application.evaluation_input_rechecks import HistoricalChatCounters
from gridcrew_application.model_execution import NativeModelExecutionVerifier
from gridcrew_application.model_messages import ModelMessageInputEstimator, ModelMessageTokenCounter
from gridcrew_application.registry import RegistryService
from gridcrew_application.registry_resolution import DeploymentCatalog
from gridcrew_application.runtime_policies import RuntimePolicyService
from gridcrew_contracts.model_observations import ModelWireContext
from gridcrew_domain import ActorType
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from gridcrew_persistence import SqlExecutionFactStore
from gridcrew_persistence.agent_decision_evidence import CandidateDecoder, SqlAgentDecisionEvidence
from gridcrew_persistence.model_budget_accounts import SqlBoundModelBudgetAccounts
from gridcrew_persistence.model_budget_admission import SqlTaskModelBudgetAdmission
from gridcrew_persistence.model_charges import SqlModelChargeVerification
from gridcrew_persistence.model_execution import SqlTaskExecutionProof
from gridcrew_persistence.model_input_evidence import Encoder, EstimatedEncoder, SqlModelInputReader
from gridcrew_persistence.model_observations import (
    Normalizer,
    ObservationBlobs,
    SqlModelTransportObservations,
)
from gridcrew_persistence.model_repairs import SqlModelRepairs
from gridcrew_persistence.model_task_usage import SqlModelTaskUsageLimits
from gridcrew_persistence.model_test_costs import SqlModelTestCosts
from gridcrew_persistence.model_usage import SqlModelUsageEstimates


@dataclass(frozen=True, slots=True, repr=False)
class DecisionReadAssets:
    collector: AuthorizationSubject
    counter: ModelMessageTokenCounter
    encoder: Encoder
    normalizer: Normalizer
    decoder: CandidateDecoder
    rejection_classifier: Callable[[ModelWireContext, bytes], bool]
    historical_counters: HistoricalChatCounters | None = None
    estimated_inputs_enabled: bool = False
    estimated_encoder: EstimatedEncoder | None = None
    input_estimator: ModelMessageInputEstimator | None = None

    def __post_init__(self) -> None:
        if type(self.estimated_inputs_enabled) is not bool or (
            (self.estimated_encoder is not None, self.input_estimator is not None)
            != (self.estimated_inputs_enabled, self.estimated_inputs_enabled)
        ):
            raise ValueError(
                "Decision input profile requires a complete explicit codec and estimator"
            )
        if (
            self.collector.actor_type is not ActorType.SERVICE
            or self.collector.authentication_method is not AuthenticationMethod.TRUSTED_SYSTEM
            or self.collector.principal_id.int == 0
            or self.collector.tenant_id.int == 0
            or any(
                value is None
                for value in (
                    self.counter,
                    self.encoder,
                    self.normalizer,
                    self.decoder,
                    self.rejection_classifier,
                )
            )
        ):
            raise ValueError(
                "Decision reading requires trusted collector and complete explicit assets"
            )


DecisionSource = SqlAgentDecisionEvidence | DecisionReadAssets


def decision_collector(source: DecisionSource) -> AuthorizationSubject:
    return source.collector if isinstance(source, DecisionReadAssets) else source._collector


def decision_uses_observed_usage(source: DecisionSource) -> bool:
    return (
        source.estimated_inputs_enabled
        if isinstance(source, DecisionReadAssets)
        else source._estimated_inputs_enabled
    ) is True


def decision_reader(
    source: DecisionSource,
    engine: AsyncEngine,
    authorization: AuthorizationService,
    registry: RegistryService,
    policies: RuntimePolicyService,
    artifacts: ArtifactService,
    blobs: ObservationBlobs,
    native: NativeModelExecutionVerifier,
    capabilities: tuple[AgentCapabilityContract, ...],
    deployment: DeploymentCatalog,
    *,
    environment: str,
) -> SqlAgentDecisionEvidence:
    if isinstance(source, SqlAgentDecisionEvidence):
        if source._environment != environment:
            raise ValueError("Decision storage environment differs")
        return source
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    observations = SqlModelTransportObservations(
        sessions,
        authorization,
        source.collector,
        blobs,
        source.normalizer,
        environment=environment,
        rejection_classifier=source.rejection_classifier,
    )
    admission = SqlTaskModelBudgetAdmission(
        authorization,
        ExecutionFactService(
            authorization,
            SqlExecutionFactStore.from_engine(engine),
            environment=environment,
            deployment_catalog=deployment,
        ),
        policies,
        SqlBoundModelBudgetAccounts(),
        SqlModelChargeVerification(observations, artifacts),
    )
    inputs = SqlModelInputReader(
        authorization,
        source.collector,
        blobs,
        source.encoder,
        source.counter,
        environment=environment,
        historical_counters=source.historical_counters,
        estimated_inputs_enabled=source.estimated_inputs_enabled,
        estimated_encoder=source.estimated_encoder,
        input_estimator=source.input_estimator,
    )
    result = SqlAgentDecisionEvidence(
        sessions,
        admission,
        SqlTaskExecutionProof(native),
        authorization,
        source.collector,
        AgentDecisionChecker(registry, policies, artifacts, native, capabilities, deployment),
        observations,
        inputs,
        source.decoder,
        blobs,
        environment=environment,
        read_only=True,
        estimated_inputs_enabled=source.estimated_inputs_enabled,
        usage_limits=SqlModelTaskUsageLimits(
            observations,
            enabled=True,
            test_costs=SqlModelTestCosts(
                SqlModelUsageEstimates(observations, estimated_inputs_enabled=True), enabled=True
            ),
        )
        if source.estimated_inputs_enabled
        else None,
    )
    result.configure_repairs(
        lambda current: SqlModelRepairs(current, inputs, authorization, source.collector)
    )
    return result
