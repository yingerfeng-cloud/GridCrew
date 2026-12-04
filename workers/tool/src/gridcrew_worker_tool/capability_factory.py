"""Compose governed capabilities from explicit process-owned persistent decision services."""

from dataclasses import dataclass
from importlib.resources import files

from gridcrew_application import (
    ArtifactService,
    AuthenticationMethod,
    AuthorizationService,
    AuthorizationSubject,
    PlatformService,
)
from gridcrew_application.connector_environments import ConnectorEnvironmentService
from gridcrew_application.connector_targets import ConnectorTargetCatalog
from gridcrew_application.evaluation_sources import EvaluationSourceReader
from gridcrew_application.nested_tools import NestedToolResolver
from gridcrew_application.registry import RegistryService
from gridcrew_application.runtime_policies import RuntimePolicyService
from gridcrew_application.task_input_values import CheckedTaskAgentInputValues
from gridcrew_config import Settings
from gridcrew_contracts.file_inspection_v2 import FILE_SKILL_BINDING_V2, FILE_TOOL_BINDING_V2
from gridcrew_contracts.file_inspection_v3 import (
    FILE_SKILL_BINDING_V3,
    FILE_TOOL_BINDING_V3,
)
from gridcrew_domain import ActorType
from gridcrew_object_store import S3ObjectStore
from gridcrew_persistence import (
    SqlArtifactStore,
    SqlAuthorizationReader,
    SqlPlatformStore,
    SqlSecurityAuditWriter,
)
from gridcrew_persistence.agent_decision_evidence import SqlAgentDecisionEvidence
from gridcrew_persistence.approval_authorizations import SqlApprovalDecisionAuthorizations
from gridcrew_persistence.capability_attempts import SqlCapabilityAttempts
from gridcrew_persistence.capability_call_checks import SqlCapabilityCallChecks
from gridcrew_persistence.capability_outputs import SqlTaskCapabilityOutputs
from gridcrew_persistence.capability_registrations import SqlCapabilityRegistrations
from gridcrew_persistence.citation_skill_results import SqlCitationSkillResults
from gridcrew_persistence.connector_environments import SqlConnectorEnvironmentStore
from gridcrew_persistence.decision_reading import (
    DecisionSource,
    decision_collector,
    decision_reader,
)
from gridcrew_persistence.delivery_review_skill_results import SqlDeliveryReviewSkillResults
from gridcrew_persistence.document_fact_skill_results import SqlDocumentFactSkillResults
from gridcrew_persistence.document_tool_dispatches import SqlDocumentToolDispatches
from gridcrew_persistence.document_tool_results import SqlDocumentToolResults
from gridcrew_persistence.evaluation_sources import SqlEvaluationSourceProofStore
from gridcrew_persistence.file_skill_results import SqlFileSkillResults
from gridcrew_persistence.file_skill_results_v2 import SqlFileSkillResultsV2
from gridcrew_persistence.file_skill_results_v3 import SqlFileSkillResultsV3
from gridcrew_persistence.file_tool_authorizations import SqlFileToolReadAuthorizations
from gridcrew_persistence.file_tool_authorizations_v2 import SqlFileToolReadAuthorizationsV2
from gridcrew_persistence.file_tool_authorizations_v3 import SqlFileToolReadAuthorizationsV3
from gridcrew_persistence.file_tool_dispatches import SqlFileToolDispatches
from gridcrew_persistence.file_tool_dispatches_v2 import SqlFileToolDispatchesV2
from gridcrew_persistence.file_tool_dispatches_v3 import SqlFileToolDispatchesV3
from gridcrew_persistence.file_tool_results import SqlFileToolResults
from gridcrew_persistence.file_tool_results_v2 import SqlFileToolResultsV2
from gridcrew_persistence.file_tool_results_v3 import SqlFileToolResultsV3
from gridcrew_persistence.model_input_exports import SqlModelInputExportProof
from gridcrew_persistence.nested_tool_calls import SqlNestedToolCalls
from gridcrew_persistence.prior_fault_readers import prior_fault_reader_from_engine
from gridcrew_persistence.publication_authorizations import SqlPublicationSendAuthorizations
from gridcrew_persistence.publication_preview_checks import SqlPublicationPreviewChecks
from gridcrew_persistence.publication_preview_evidence import SqlPublicationPreviewEvidence
from gridcrew_persistence.publication_result_reader import SqlPublicationResultReader
from gridcrew_persistence.publication_results import SqlPublicationResults
from gridcrew_persistence.publication_write_checks import SqlPublicationWriteChecks
from gridcrew_persistence.registry import SqlRegistryStore
from gridcrew_persistence.runtime_policies import SqlRuntimePolicyStore
from gridcrew_persistence.task_agent_approval_escalation import SqlTaskAgentApprovalEscalation
from gridcrew_persistence.task_agent_approval_opening import SqlTaskAgentApprovalPreparer
from gridcrew_persistence.task_agent_approval_rounds import SqlTaskAgentApprovalSubjects
from gridcrew_persistence.task_agent_input_opening import SqlTaskAgentInputOpener
from gridcrew_persistence.task_agent_plans import SqlTaskAgentPlanReader
from gridcrew_persistence.task_agent_review_inputs import SqlTaskAgentReviewInputs
from gridcrew_persistence.task_agent_steps import SqlTaskAgentStepReader
from gridcrew_persistence.task_input_value_sources import SqlTaskInputValueSource
from gridcrew_persistence.task_publication_dispatches import SqlTaskPublicationDispatches
from gridcrew_persistence.task_publication_previews import SqlTaskPublicationPreviews
from gridcrew_persistence.tool_authorizations import SqlDocumentToolSendAuthorizations
from gridcrew_temporal_workflows.agent_approval_execution import (
    TemporalTaskAgentApprovalRoundVerifier,
)
from gridcrew_temporal_workflows.approval_escalation import TemporalApprovalEscalationVerifier
from gridcrew_temporal_workflows.model_execution import TemporalModelExecutionVerifier
from gridcrew_temporal_workflows.publication_preview_execution import (
    TemporalTaskPublicationPreviewVerifier,
)
from gridcrew_temporal_workflows.publication_write_execution import (
    TemporalTaskPublicationWriteVerifier,
)
from gridcrew_temporal_workflows.review_agent_execution import TemporalTaskAgentReviewVerifier
from gridcrew_temporal_workflows.task_agent_execution import (
    TemporalTaskAgentApprovalOpenVerifier,
    TemporalTaskAgentInputOpenVerifier,
    TemporalTaskAgentPlanVerifier,
    TemporalTaskAgentStepVerifier,
)
from gridcrew_tool_gateway.agent_contracts import deployed_agent_contracts
from gridcrew_tool_gateway.connector_credentials import SyntheticConnectorCredentials
from gridcrew_tool_gateway.delivery_review_bindings import delivery_review_binding
from gridcrew_tool_gateway.deployment_catalog import packaged_deployment_catalog
from gridcrew_tool_gateway.document_connector import (
    ConnectorCredentialResolver,
    document_connector_binding,
)
from gridcrew_tool_gateway.document_fact_bindings import document_fact_binding
from gridcrew_tool_gateway.file_inspection_v2 import (
    TaskFileInspectionGatewayV2,
    file_inspection_v2_bindings,
)
from gridcrew_tool_gateway.file_inspection_v3 import (
    TaskFileInspectionGatewayV3,
    file_inspection_v3_bindings,
)
from gridcrew_tool_gateway.platform_tools import (
    CITATION_SKILL_BINDING,
    DOCUMENT_TOOL_BINDING,
    FILE_SKILL_BINDING,
    FILE_TOOL_BINDING,
    TaskFileInspectionGateway,
    platform_bindings,
)
from gridcrew_tool_gateway.prior_fault_sources import GatewayPriorFaultSource
from gridcrew_tool_gateway.publication_bindings import publication_bindings
from gridcrew_tool_gateway.registry_diagnostic_authority import RegistryDiagnosticAuthority
from gridcrew_tool_gateway.task_document_gateway import TaskDocumentReadGateway
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from temporalio.client import Client

from gridcrew_worker_tool.capability_activities import TaskCapabilityActivities
from gridcrew_worker_tool.capability_execution import TaskCapabilityExecutor
from gridcrew_worker_tool.citation_skill_execution import TaskCitationSkillExecutor
from gridcrew_worker_tool.delivery_review_execution import TaskDeliveryReviewSkillExecutor
from gridcrew_worker_tool.document_fact_skill_execution import TaskDocumentFactSkillExecutor
from gridcrew_worker_tool.file_skill_execution import TaskFileSkillExecutor
from gridcrew_worker_tool.file_skill_execution_v2 import TaskFileSkillExecutorV2
from gridcrew_worker_tool.file_skill_execution_v3 import TaskFileSkillExecutorV3
from gridcrew_worker_tool.publication_execution import TaskPublicationExecutor
from gridcrew_worker_tool.publication_preview_activities import (
    PublicationPreviewCredentials,
    TaskPublicationPreviewActivities,
    TaskPublicationPreviewExecutor,
)
from gridcrew_worker_tool.task_agent_activities import TaskAgentPlanActivities
from gridcrew_worker_tool.task_agent_approval_escalation import (
    TaskAgentApprovalEscalationActivities,
)
from gridcrew_worker_tool.task_agent_approval_opening import TaskAgentApprovalOpenActivities
from gridcrew_worker_tool.task_agent_input_opening import TaskAgentInputOpenActivities
from gridcrew_worker_tool.task_agent_review_inputs import TaskAgentReviewActivities


@dataclass(frozen=True, slots=True, repr=False)
class CapabilityBindings:
    collector: AuthorizationSubject
    decisions: DecisionSource
    connector_targets: ConnectorTargetCatalog
    credentials: ConnectorCredentialResolver | None = None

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
                "Capabilities require trusted collector and decision services in one tenant"
            )


@dataclass(frozen=True, slots=True, repr=False)
class CapabilityComposition:
    plans: TaskAgentPlanActivities
    capabilities: TaskCapabilityActivities
    input_values: CheckedTaskAgentInputValues
    input_opening: TaskAgentInputOpenActivities
    approval_opening: TaskAgentApprovalOpenActivities | None = None
    approval_subjects: SqlTaskAgentApprovalSubjects | None = None
    review_inputs: TaskAgentReviewActivities | None = None
    approval_escalation: TaskAgentApprovalEscalationActivities | None = None
    publication_previews: TaskPublicationPreviewActivities | None = None
    publication_dispatches: SqlTaskPublicationDispatches | None = None
    publication_results: SqlPublicationResults | None = None
    approval_authorizations: SqlApprovalDecisionAuthorizations | None = None


def capability_activities(
    settings: Settings, engine: AsyncEngine, client: Client, bindings: CapabilityBindings
) -> CapabilityComposition:
    if (
        isinstance(bindings.decisions, SqlAgentDecisionEvidence)
        and bindings.decisions._environment != settings.env.value
    ):
        raise ValueError("Capability decision storage environment differs")
    credentials = (
        bindings.credentials
        if bindings.credentials is not None
        else SyntheticConnectorCredentials(bindings.connector_targets)
    )
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    authorization = AuthorizationService(
        SqlAuthorizationReader.from_engine(engine), SqlSecurityAuditWriter.from_engine(engine)
    )
    deployment = packaged_deployment_catalog(files("gridcrew_temporal_workflows"))
    blobs = S3ObjectStore(settings)
    artifacts = ArtifactService(
        authorization,
        SqlArtifactStore.from_engine(engine),
        blobs,
        environment=settings.env.value,
        max_upload_bytes=settings.artifact_max_upload_bytes,
    )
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
    plan_reader = SqlTaskAgentPlanReader(sessions, decisions, TemporalTaskAgentPlanVerifier(client))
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
    preview_store = SqlTaskPublicationPreviews(
        SqlPublicationPreviewChecks(
            sessions,
            plan_reader,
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
        ),
        authorizations=SqlPublicationSendAuthorizations(
            sessions, authorization, bindings.collector, blobs, environment=settings.env.value
        ),
    )
    preview_evidence = SqlPublicationPreviewEvidence(
        preview_store, authorization, bindings.collector, artifacts
    )
    native = TemporalTaskAgentStepVerifier(client)
    source = SqlTaskAgentStepReader(sessions, decisions, native, preview_evidence)
    registrations = SqlCapabilityRegistrations(sessions, source, authorization)
    publication_reader = SqlPublicationResultReader(
        sessions,
        authorization,
        preview_store.checks,
        preview_evidence,
        PlatformService(authorization, SqlPlatformStore.from_engine(engine)),
    )
    nested = SqlNestedToolCalls(sessions, registrations, native, NestedToolResolver(contracts))
    outputs = SqlTaskCapabilityOutputs(
        sessions,
        registrations,
        registry,
        policies,
        artifacts,
        contracts,
        environments=environments,
        publications=publication_reader,
    )
    checks = SqlCapabilityCallChecks(
        sessions,
        registrations,
        registry,
        policies,
        PlatformService(authorization, SqlPlatformStore.from_engine(engine)),
        artifacts,
        environments,
        nested,
        outputs,
    )
    attempts = SqlCapabilityAttempts(sessions, registrations, native, nested)
    deployed = {b.binding_id: b for b in platform_bindings()}
    file_dispatches = SqlFileToolDispatches(
        sessions,
        checks,
        attempts,
        native,
        deployed[FILE_TOOL_BINDING],
        authorizations=SqlFileToolReadAuthorizations(
            sessions, authorization, bindings.collector, blobs, environment=settings.env.value
        ),
    )
    deployed_v2 = {b.binding_id: b for b in file_inspection_v2_bindings()}
    file_dispatches_v2 = SqlFileToolDispatchesV2(
        sessions,
        checks,
        attempts,
        native,
        deployed_v2[FILE_TOOL_BINDING_V2],
        authorizations=SqlFileToolReadAuthorizationsV2(
            sessions, authorization, bindings.collector, blobs, environment=settings.env.value
        ),
    )
    deployed_v3 = {b.binding_id: b for b in file_inspection_v3_bindings()}
    file_dispatches_v3 = SqlFileToolDispatchesV3(
        sessions,
        checks,
        attempts,
        native,
        deployed_v3[FILE_TOOL_BINDING_V3],
        authorizations=SqlFileToolReadAuthorizationsV3(
            sessions, authorization, bindings.collector, blobs, environment=settings.env.value
        ),
    )
    doc_dispatches = SqlDocumentToolDispatches(
        sessions,
        checks,
        attempts,
        native,
        deployed[DOCUMENT_TOOL_BINDING],
        document_connector_binding(),
        bindings.connector_targets,
        authorizations=SqlDocumentToolSendAuthorizations(
            sessions, authorization, bindings.collector, blobs, environment=settings.env.value
        ),
    )
    file_results = SqlFileToolResults(
        sessions, file_dispatches, authorization, bindings.collector, artifacts, outputs
    )
    file_results_v2 = SqlFileToolResultsV2(
        sessions, file_dispatches_v2, authorization, bindings.collector, artifacts, outputs
    )
    file_results_v3 = SqlFileToolResultsV3(
        sessions, file_dispatches_v3, authorization, bindings.collector, artifacts, outputs
    )
    doc_results = SqlDocumentToolResults(
        sessions, doc_dispatches, authorization, bindings.collector, artifacts, outputs
    )
    file_gateway = TaskFileInspectionGateway(file_dispatches, artifacts)
    file_gateway_v2 = TaskFileInspectionGatewayV2(file_dispatches_v2, artifacts)
    file_gateway_v3 = TaskFileInspectionGatewayV3(file_dispatches_v3, artifacts)
    doc_gateway = TaskDocumentReadGateway(doc_dispatches, credentials)
    file_skills = SqlFileSkillResults(
        sessions,
        checks,
        attempts,
        native,
        authorization,
        bindings.collector,
        artifacts,
        outputs,
        deployed[FILE_SKILL_BINDING],
    )
    file_skills_v2 = SqlFileSkillResultsV2(
        sessions,
        checks,
        attempts,
        native,
        authorization,
        bindings.collector,
        artifacts,
        outputs,
        deployed_v2[FILE_SKILL_BINDING_V2],
    )
    file_skills_v3 = SqlFileSkillResultsV3(
        sessions,
        checks,
        attempts,
        native,
        authorization,
        bindings.collector,
        artifacts,
        outputs,
        deployed_v3[FILE_SKILL_BINDING_V3],
    )
    citations = SqlCitationSkillResults(
        sessions,
        checks,
        attempts,
        native,
        authorization,
        bindings.collector,
        artifacts,
        outputs,
        deployed[CITATION_SKILL_BINDING],
    )
    fact_skills = SqlDocumentFactSkillResults(
        sessions,
        checks,
        attempts,
        native,
        authorization,
        bindings.collector,
        artifacts,
        outputs,
        document_fact_binding(),
    )
    publication_store = SqlTaskPublicationDispatches(
        SqlPublicationWriteChecks(
            decisions,
            TemporalTaskPublicationWriteVerifier(client),
            preview_store.checks,
            preview_evidence,
            outputs,
            PlatformService(authorization, SqlPlatformStore.from_engine(engine)),
        ),
        authorizations=SqlPublicationSendAuthorizations(
            sessions, authorization, bindings.collector, blobs, environment=settings.env.value
        ),
    )
    publication_results = SqlPublicationResults(
        sessions,
        publication_store,
        authorization,
        bindings.collector,
        artifacts,
        publication_reader,
    )
    executor = TaskCapabilityExecutor(
        checks,
        file_gateway,
        file_results,
        doc_gateway,
        doc_results,
        TaskFileSkillExecutor(file_skills, file_gateway, file_results),
        TaskCitationSkillExecutor(citations, doc_gateway, doc_results),
        TaskPublicationExecutor(
            publication_store,
            publication_results,
            outputs,
            artifacts,
            PublicationPreviewCredentials(credentials),
        ),
        document_fact_skill=TaskDocumentFactSkillExecutor(fact_skills, doc_gateway, doc_results),
        delivery_review_skill=TaskDeliveryReviewSkillExecutor(
            SqlDeliveryReviewSkillResults(
                sessions,
                checks,
                attempts,
                native,
                authorization,
                bindings.collector,
                artifacts,
                outputs,
                delivery_review_binding(),
            )
        ),
        file_gateway_v2=file_gateway_v2,
        file_results_v2=file_results_v2,
        file_skill_v2=TaskFileSkillExecutorV2(file_skills_v2, file_gateway_v2, file_results_v2),
        file_gateway_v3=file_gateway_v3,
        file_results_v3=file_results_v3,
        file_skill_v3=TaskFileSkillExecutorV3(file_skills_v3, file_gateway_v3, file_results_v3),
    )
    return CapabilityComposition(
        TaskAgentPlanActivities(plan_reader),
        TaskCapabilityActivities(executor),
        CheckedTaskAgentInputValues(
            registry, artifacts, contracts, deployment, source=SqlTaskInputValueSource(sessions)
        ),
        TaskAgentInputOpenActivities(
            SqlTaskAgentInputOpener(
                sessions, plan_reader, TemporalTaskAgentInputOpenVerifier(client), authorization
            )
        ),
        TaskAgentApprovalOpenActivities(
            SqlTaskAgentApprovalPreparer(
                sessions,
                plan_reader,
                TemporalTaskAgentApprovalOpenVerifier(client),
                authorization,
                registry,
                preview_evidence,
            )
        ),
        SqlTaskAgentApprovalSubjects(
            decisions,
            authorization,
            TemporalTaskAgentApprovalRoundVerifier(client),
            preview_evidence,
        ),
        TaskAgentReviewActivities(
            SqlTaskAgentReviewInputs(
                sessions,
                SqlTaskAgentApprovalSubjects(decisions, authorization, None, preview_evidence),
                TemporalTaskAgentReviewVerifier(client),
            )
        ),
        TaskAgentApprovalEscalationActivities(
            SqlTaskAgentApprovalEscalation(
                sessions,
                SqlTaskAgentApprovalSubjects(decisions, authorization, None, preview_evidence),
                TemporalApprovalEscalationVerifier(client),
            )
        ),
        TaskPublicationPreviewActivities(
            TaskPublicationPreviewExecutor(
                preview_store, preview_evidence, PublicationPreviewCredentials(credentials)
            )
        ),
        publication_store,
        publication_results,
        SqlApprovalDecisionAuthorizations(
            sessions, authorization, bindings.collector, blobs, environment=settings.env.value
        ),
    )
