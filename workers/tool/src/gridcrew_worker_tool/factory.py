"""Compose original Task controls with the actual M3 preparation service, without model I/O."""

from importlib.resources import files

from gridcrew_application import ArtifactService, AuthorizationService, ExecutionFactService
from gridcrew_application.runtime_policies import RuntimePolicyService
from gridcrew_config import Settings
from gridcrew_object_store import S3ObjectStore
from gridcrew_persistence import (
    SqlArtifactStore,
    SqlAuthorizationReader,
    SqlExecutionFactStore,
    SqlSecurityAuditWriter,
    SqlTaskActivityStore,
    SqlTaskCompensationStore,
)
from gridcrew_persistence.runtime_policies import SqlRuntimePolicyStore
from gridcrew_persistence.task_agent_controls import SqlTaskAgentControlStore
from gridcrew_persistence.task_agent_preparation import SqlTaskAgentPreparer
from gridcrew_tool_gateway.deployment_catalog import packaged_deployment_catalog
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from gridcrew_worker_tool.task_activities import TaskControlActivities
from gridcrew_worker_tool.task_agent_controls import TaskAgentControlActivities


def task_control_activities(settings: Settings, engine: AsyncEngine) -> TaskControlActivities:
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    authorization = AuthorizationService(
        SqlAuthorizationReader.from_engine(engine), SqlSecurityAuditWriter.from_engine(engine)
    )
    execution = ExecutionFactService(
        authorization,
        SqlExecutionFactStore.from_engine(engine),
        environment=settings.env.value,
        deployment_catalog=packaged_deployment_catalog(files("gridcrew_temporal_workflows")),
    )
    policies = RuntimePolicyService(authorization, SqlRuntimePolicyStore.from_engine(engine))
    artifacts = ArtifactService(
        authorization,
        SqlArtifactStore.from_engine(engine),
        S3ObjectStore(settings),
        environment=settings.env.value,
        max_upload_bytes=settings.artifact_max_upload_bytes,
    )
    preparer = SqlTaskAgentPreparer(sessions, authorization, execution, policies, artifacts)
    agent = SqlTaskAgentControlStore(sessions, authorization, artifacts)
    return TaskControlActivities(
        SqlTaskActivityStore(sessions, authorization, agent_preparer=preparer),
        SqlTaskCompensationStore.from_engine(engine, agent_controls=agent),
        agent=TaskAgentControlActivities(agent),
    )
