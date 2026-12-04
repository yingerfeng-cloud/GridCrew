"""Recheck candidate tests through the same source, Artifact and release services."""

from gridcrew_application import (
    ArtifactService,
    AuthorizationService,
    ExecutionFactService,
    PlatformService,
)
from gridcrew_application.connector_environments import ConnectorEnvironmentService
from gridcrew_application.employee_assembly import AssemblyDraftService
from gridcrew_application.evaluation_datasets import EvaluationDatasetService
from gridcrew_application.evaluation_sources import EvaluationSourceReader
from gridcrew_application.knowledge import KnowledgeService
from gridcrew_application.registry import RegistryService
from gridcrew_application.registry_resolution import DeploymentCatalog
from gridcrew_application.runtime_policies import RuntimePolicyService
from gridcrew_application.sandbox_tasks import SandboxTaskService
from gridcrew_application.task_human_assignments import TaskHumanAssignmentValidator
from gridcrew_config import Settings
from gridcrew_object_store import S3ObjectStore
from gridcrew_persistence import SqlArtifactStore, SqlExecutionFactStore, SqlPlatformStore
from gridcrew_persistence.employee_assembly import SqlAssemblyDraftStore
from gridcrew_persistence.evaluation_datasets import SqlEvaluationDatasetStore
from gridcrew_persistence.evaluation_sources import SqlEvaluationSourceProofStore
from gridcrew_persistence.knowledge import SqlKnowledgeStore
from gridcrew_persistence.runtime_policies import SqlRuntimePolicyStore
from gridcrew_persistence.sandbox_tasks import SqlSandboxTasks
from sqlalchemy.ext.asyncio import AsyncEngine


def sandbox_task_service(
    settings: Settings,
    engine: AsyncEngine,
    authorization: AuthorizationService,
    registry: RegistryService,
    environments: ConnectorEnvironmentService,
    catalog: DeploymentCatalog,
    humans: TaskHumanAssignmentValidator,
) -> SandboxTaskService:
    policies = RuntimePolicyService(authorization, SqlRuntimePolicyStore.from_engine(engine))
    artifacts = ArtifactService(
        authorization,
        SqlArtifactStore.from_engine(engine),
        S3ObjectStore(settings),
        environment=settings.env.value,
        max_upload_bytes=settings.artifact_max_upload_bytes,
    )
    drafts = AssemblyDraftService(
        authorization,
        SqlAssemblyDraftStore.from_engine(engine),
        registry,
        policies,
        catalog,
        KnowledgeService(authorization, SqlKnowledgeStore.from_engine(engine)),
        environments,
    )
    execution = ExecutionFactService(
        authorization,
        SqlExecutionFactStore.from_engine(engine),
        environment=settings.env.value,
        deployment_catalog=catalog,
        assembly_reader=drafts,
    )
    datasets = EvaluationDatasetService(
        authorization,
        PlatformService(authorization, SqlPlatformStore.from_engine(engine)),
        EvaluationSourceReader(
            SqlEvaluationSourceProofStore.from_engine(engine), artifacts, environments
        ),
        SqlEvaluationDatasetStore.from_engine(engine),
    )
    return SandboxTaskService(
        authorization,
        drafts,
        datasets,
        execution,
        policies,
        artifacts,
        humans,
        SqlSandboxTasks.from_engine(engine, authorization),
    )
