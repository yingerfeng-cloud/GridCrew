"""Server-owned actual delivery services; no caller flags, raw model body or credential loader."""

from dataclasses import dataclass
from importlib.resources import files

from gridcrew_application import (
    ArtifactService,
    AuthenticationMethod,
    AuthorizationService,
    AuthorizationSubject,
)
from gridcrew_application.connector_environments import (
    ConnectorEnvironmentService,
)
from gridcrew_application.connector_targets import ConnectorTargetCatalog
from gridcrew_application.registry import RegistryService
from gridcrew_application.runtime_policies import RuntimePolicyService
from gridcrew_config import Settings
from gridcrew_domain import ActorType
from gridcrew_object_store import S3ObjectStore
from gridcrew_persistence import SqlArtifactStore, SqlAuthorizationReader, SqlSecurityAuditWriter
from gridcrew_persistence.agent_decision_evidence import SqlAgentDecisionEvidence
from gridcrew_persistence.capability_outputs import SqlTaskCapabilityOutputs
from gridcrew_persistence.capability_registrations import SqlCapabilityRegistrations
from gridcrew_persistence.connector_environments import SqlConnectorEnvironmentStore
from gridcrew_persistence.registry import SqlRegistryStore
from gridcrew_persistence.runtime_policies import SqlRuntimePolicyStore
from gridcrew_persistence.task_agent_delivery import SqlTaskAgentDeliveryReader
from gridcrew_persistence.task_agent_delivery_publication import SqlTaskAgentDeliveryPublisher
from gridcrew_persistence.task_agent_steps import SqlTaskAgentStepReader
from gridcrew_temporal_workflows.task_agent_execution import (
    TemporalTaskAgentDeliveryVerifier,
    TemporalTaskAgentStepVerifier,
)
from gridcrew_tool_gateway.agent_contracts import platform_agent_contracts
from gridcrew_tool_gateway.deployment_catalog import packaged_deployment_catalog
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from temporalio.client import Client

from gridcrew_worker_artifact.task_delivery import TaskAgentDeliveryActivities


@dataclass(frozen=True, slots=True, repr=False)
class DeliveryBindings:
    collector: AuthorizationSubject
    decisions: SqlAgentDecisionEvidence
    connector_targets: ConnectorTargetCatalog

    def __post_init__(self) -> None:
        if (
            self.collector.actor_type is not ActorType.SERVICE
            or self.collector.authentication_method is not AuthenticationMethod.TRUSTED_SYSTEM
            or self.collector.principal_id.int == 0
            or self.collector.tenant_id.int == 0
            or self.decisions._collector.tenant_id != self.collector.tenant_id
            or self.connector_targets is None
        ):
            raise ValueError(
                "Task delivery requires same-tenant trusted collector and decision services"
            )


def delivery_activities(
    settings: Settings, engine: AsyncEngine, client: Client, bindings: DeliveryBindings
) -> TaskAgentDeliveryActivities:
    if bindings.decisions._environment != settings.env.value:
        raise ValueError("Task delivery decision storage environment differs")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    authorization = AuthorizationService(
        SqlAuthorizationReader.from_engine(engine), SqlSecurityAuditWriter.from_engine(engine)
    )
    artifacts = ArtifactService(
        authorization,
        SqlArtifactStore.from_engine(engine),
        S3ObjectStore(settings),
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
    pending = SqlTaskAgentStepReader(
        sessions, bindings.decisions, TemporalTaskAgentStepVerifier(client)
    )
    registrations = SqlCapabilityRegistrations(sessions, pending, authorization)
    delivery = SqlTaskAgentDeliveryReader(
        sessions, bindings.decisions, TemporalTaskAgentDeliveryVerifier(client)
    )
    outputs = SqlTaskCapabilityOutputs(
        sessions,
        registrations,
        registry,
        policies,
        artifacts,
        platform_agent_contracts(),
        environments=environments,
        delivery=delivery,
    )
    publisher = SqlTaskAgentDeliveryPublisher(
        sessions, delivery, outputs, authorization, bindings.collector, artifacts
    )
    return TaskAgentDeliveryActivities(publisher)
