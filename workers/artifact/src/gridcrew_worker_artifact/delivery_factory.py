"""Server-owned actual delivery services; no caller flags, raw model body or credential loader."""

from dataclasses import dataclass
from importlib.resources import files

from gridcrew_application import (
    ArtifactService,
    AuthenticationMethod,
    AuthorizationService,
    AuthorizationSubject,
    PlatformService,
)
from gridcrew_application.connector_environments import (
    ConnectorEnvironmentService,
)
from gridcrew_application.connector_targets import ConnectorTargetCatalog
from gridcrew_application.evaluation_sources import EvaluationSourceReader
from gridcrew_application.registry import RegistryService
from gridcrew_application.runtime_policies import RuntimePolicyService
from gridcrew_config import Settings
from gridcrew_domain import ActorType
from gridcrew_object_store import S3ObjectStore
from gridcrew_persistence import (
    SqlArtifactStore,
    SqlAuthorizationReader,
    SqlPlatformStore,
    SqlSecurityAuditWriter,
)
from gridcrew_persistence.agent_decision_evidence import SqlAgentDecisionEvidence
from gridcrew_persistence.capability_outputs import SqlTaskCapabilityOutputs
from gridcrew_persistence.capability_registrations import SqlCapabilityRegistrations
from gridcrew_persistence.connector_environments import SqlConnectorEnvironmentStore
from gridcrew_persistence.decision_reading import (
    DecisionSource,
    decision_collector,
    decision_reader,
)
from gridcrew_persistence.evaluation_sources import SqlEvaluationSourceProofStore
from gridcrew_persistence.model_input_exports import SqlModelInputExportProof
from gridcrew_persistence.prior_fault_readers import prior_fault_reader_from_engine
from gridcrew_persistence.publication_authorizations import SqlPublicationSendAuthorizations
from gridcrew_persistence.publication_preview_checks import SqlPublicationPreviewChecks
from gridcrew_persistence.publication_preview_evidence import SqlPublicationPreviewEvidence
from gridcrew_persistence.publication_result_reader import SqlPublicationResultReader
from gridcrew_persistence.registry import SqlRegistryStore
from gridcrew_persistence.runtime_policies import SqlRuntimePolicyStore
from gridcrew_persistence.task_agent_delivery import SqlTaskAgentDeliveryReader
from gridcrew_persistence.task_agent_delivery_publication import SqlTaskAgentDeliveryPublisher
from gridcrew_persistence.task_agent_plans import SqlTaskAgentPlanReader
from gridcrew_persistence.task_agent_steps import SqlTaskAgentStepReader
from gridcrew_persistence.task_delivery_authorizations import SqlTaskDeliveryAuthorizations
from gridcrew_persistence.task_publication_previews import SqlTaskPublicationPreviews
from gridcrew_temporal_workflows.model_execution import TemporalModelExecutionVerifier
from gridcrew_temporal_workflows.publication_preview_execution import (
    TemporalTaskPublicationPreviewVerifier,
)
from gridcrew_temporal_workflows.task_agent_execution import (
    TemporalTaskAgentDeliveryVerifier,
    TemporalTaskAgentPlanVerifier,
    TemporalTaskAgentStepVerifier,
)
from gridcrew_tool_gateway.agent_contracts import deployed_agent_contracts
from gridcrew_tool_gateway.deployment_catalog import packaged_deployment_catalog
from gridcrew_tool_gateway.prior_fault_sources import GatewayPriorFaultSource
from gridcrew_tool_gateway.publication_bindings import publication_bindings
from gridcrew_tool_gateway.registry_diagnostic_authority import RegistryDiagnosticAuthority
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from temporalio.client import Client

from gridcrew_worker_artifact.task_delivery import TaskAgentDeliveryActivities


@dataclass(frozen=True, slots=True, repr=False)
class DeliveryBindings:
    collector: AuthorizationSubject
    decisions: DecisionSource
    connector_targets: ConnectorTargetCatalog
    capability_collector: AuthorizationSubject | None = None

    def __post_init__(self) -> None:
        if (
            self.collector.actor_type is not ActorType.SERVICE
            or self.collector.authentication_method is not AuthenticationMethod.TRUSTED_SYSTEM
            or self.collector.principal_id.int == 0
            or self.collector.tenant_id.int == 0
            or decision_collector(self.decisions).tenant_id != self.collector.tenant_id
            or self.connector_targets is None
        ):
            raise ValueError(
                "Task delivery requires same-tenant trusted collector and decision services"
            )
        if self.capability_collector is not None and (
            self.capability_collector.tenant_id != self.collector.tenant_id
            or self.capability_collector.principal_id.int == 0
            or self.capability_collector.actor_type is not ActorType.SERVICE
            or self.capability_collector.authentication_method
            is not AuthenticationMethod.TRUSTED_SYSTEM
        ):
            raise ValueError("Delivery needs a trusted same-tenant capability collector")


def delivery_activities(
    settings: Settings, engine: AsyncEngine, client: Client, bindings: DeliveryBindings
) -> TaskAgentDeliveryActivities:
    if (
        isinstance(bindings.decisions, SqlAgentDecisionEvidence)
        and bindings.decisions._environment != settings.env.value
    ):
        raise ValueError("Task delivery decision storage environment differs")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    authorization = AuthorizationService(
        SqlAuthorizationReader.from_engine(engine), SqlSecurityAuditWriter.from_engine(engine)
    )
    blobs = S3ObjectStore(settings)
    artifacts = ArtifactService(
        authorization,
        SqlArtifactStore.from_engine(engine),
        blobs,
        environment=settings.env.value,
        max_upload_bytes=settings.artifact_max_upload_bytes,
    )
    deployment = packaged_deployment_catalog(files("gridcrew_temporal_workflows"))
    registry = RegistryService(authorization, SqlRegistryStore.from_engine(engine), deployment)
    policies = RuntimePolicyService(authorization, SqlRuntimePolicyStore.from_engine(engine))
    environments = ConnectorEnvironmentService(
        authorization,
        SqlConnectorEnvironmentStore.from_engine(engine),
        registry,
        bindings.connector_targets,
    )
    contracts = deployed_agent_contracts()
    decisions = decision_reader(
        bindings.decisions,
        engine,
        authorization,
        registry,
        policies,
        artifacts,
        blobs,
        TemporalModelExecutionVerifier(client),
        contracts,
        deployment,
        environment=settings.env.value,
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
    preview_checks = SqlPublicationPreviewChecks(
        sessions,
        SqlTaskAgentPlanReader(sessions, decisions, TemporalTaskAgentPlanVerifier(client)),
        TemporalTaskPublicationPreviewVerifier(client),
        authorization,
        registry,
        environments,
        policies,
        artifacts,
        SqlModelInputExportProof(
            authorization,
            policies,
            artifacts,
            platform,
            EvaluationSourceReader(
                SqlEvaluationSourceProofStore.from_engine(engine), artifacts, environments
            ),
            prior_fault_inputs=prior_faults,
        ),
        *publication_bindings(),
    )
    previews = SqlPublicationPreviewEvidence(
        SqlTaskPublicationPreviews(
            preview_checks,
            authorizations=SqlPublicationSendAuthorizations(
                sessions,
                authorization,
                bindings.capability_collector or decision_collector(bindings.decisions),
                blobs,
                environment=settings.env.value,
            ),
        ),
        authorization,
        bindings.capability_collector or decision_collector(bindings.decisions),
        artifacts,
    )
    pending = SqlTaskAgentStepReader(
        sessions, decisions, TemporalTaskAgentStepVerifier(client), previews
    )
    registrations = SqlCapabilityRegistrations(sessions, pending, authorization)
    delivery = SqlTaskAgentDeliveryReader(
        sessions, decisions, TemporalTaskAgentDeliveryVerifier(client), previews
    )
    outputs = SqlTaskCapabilityOutputs(
        sessions,
        registrations,
        registry,
        policies,
        artifacts,
        contracts,
        environments=environments,
        delivery=delivery,
        publications=SqlPublicationResultReader(
            sessions, authorization, preview_checks, previews, platform
        ),
    )
    publisher = SqlTaskAgentDeliveryPublisher(
        sessions,
        delivery,
        outputs,
        authorization,
        bindings.collector,
        artifacts,
        authorizations=SqlTaskDeliveryAuthorizations(
            sessions, authorization, bindings.collector, blobs, environment=settings.env.value
        ),
    )
    return TaskAgentDeliveryActivities(publisher)
