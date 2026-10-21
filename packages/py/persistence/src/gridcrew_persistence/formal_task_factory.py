"""Compose formal selection on the existing SQL stores and process-owned byte port."""

from gridcrew_application import AuthorizationService, IdentityService, PlatformService, TaskService
from gridcrew_application.artifacts import ArtifactService
from gridcrew_application.execution import ExecutionFactService
from gridcrew_application.formal_tasks import FormalTaskService
from gridcrew_application.registry_resolution import DeploymentCatalog
from gridcrew_application.runtime_policies import RuntimePolicyService
from gridcrew_application.task_human_assignments import TaskHumanAssignmentValidator
from sqlalchemy.ext.asyncio import AsyncEngine

from gridcrew_persistence.execution import SqlExecutionFactStore
from gridcrew_persistence.formal_tasks import SqlFormalTasks
from gridcrew_persistence.identity import SqlIdentityStore
from gridcrew_persistence.platform import SqlPlatformStore
from gridcrew_persistence.runtime_policies import SqlRuntimePolicyStore
from gridcrew_persistence.tasks import SqlTaskStore


def compose_formal_tasks(
    engine: AsyncEngine,
    authorization: AuthorizationService,
    catalog: DeploymentCatalog,
    artifacts: ArtifactService,
    *,
    environment: str,
) -> FormalTaskService:
    return FormalTaskService(
        authorization,
        TaskService(authorization, SqlTaskStore.from_engine(engine), environment=environment),
        ExecutionFactService(
            authorization,
            SqlExecutionFactStore.from_engine(engine),
            environment=environment,
            deployment_catalog=catalog,
        ),
        RuntimePolicyService(authorization, SqlRuntimePolicyStore.from_engine(engine)),
        artifacts,
        TaskHumanAssignmentValidator(
            authorization, IdentityService(authorization, SqlIdentityStore.from_engine(engine))
        ),
        PlatformService(authorization, SqlPlatformStore.from_engine(engine)),
        SqlFormalTasks.from_engine(engine, authorization),
    )
