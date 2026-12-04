"""Compose original Task controls with the actual M3 preparation service, without model I/O."""

from importlib.resources import files

from gridcrew_application import ArtifactService, AuthorizationService, ExecutionFactService
from gridcrew_application.acceptance_decisions import native_argument_decision_validator
from gridcrew_application.registry import RegistryService
from gridcrew_application.runtime_policies import RuntimePolicyService
from gridcrew_application.task_input_values import CheckedTaskAgentInputValues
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
from gridcrew_persistence.registry import SqlRegistryStore
from gridcrew_persistence.runtime_policies import SqlRuntimePolicyStore
from gridcrew_persistence.task_agent_checkpoints import SqlTaskAgentCheckpointReader
from gridcrew_persistence.task_agent_controls import SqlTaskAgentControlStore
from gridcrew_persistence.task_agent_preparation import SqlTaskAgentPreparer
from gridcrew_persistence.task_input_revisions import SqlTaskInputRevisionReader
from gridcrew_persistence.task_input_value_sources import SqlTaskInputValueSource
from gridcrew_temporal_workflows.approval_cancellation import TemporalApprovalCancellationVerifier
from gridcrew_temporal_workflows.task_agent_execution import (
    TemporalTaskAgentCheckpointVerifier,
    TemporalTaskAgentRestoreVerifier,
    TemporalTaskAgentResumeVerifier,
)
from gridcrew_tool_gateway.agent_contracts import deployed_agent_contracts
from gridcrew_tool_gateway.deployment_catalog import packaged_deployment_catalog
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from temporalio.client import Client

from gridcrew_worker_tool.schedule_activities import ScheduleControlActivities
from gridcrew_worker_tool.task_activities import TaskControlActivities
from gridcrew_worker_tool.task_agent_controls import TaskAgentControlActivities


def schedule_control_activities(
    settings: Settings, engine: AsyncEngine, client: Client
) -> ScheduleControlActivities:
    from gridcrew_application import TaskService
    from gridcrew_application.formal_schedule_occurrences import FormalScheduleOccurrenceService
    from gridcrew_persistence import SqlScheduleStore, SqlTaskStore
    from gridcrew_persistence.formal_schedule_occurrences import SqlFormalScheduleOccurrences
    from gridcrew_persistence.formal_task_factory import compose_formal_tasks
    from gridcrew_temporal_workflows.schedule_execution import TemporalScheduleOccurrenceVerifier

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
    formal = compose_formal_tasks(
        engine,
        authorization,
        packaged_deployment_catalog(files("gridcrew_temporal_workflows")),
        artifacts,
        environment=settings.env.value,
    )
    task_store = SqlTaskStore.from_engine(engine)
    return ScheduleControlActivities(
        SqlScheduleStore.from_engine(engine),
        task_store,
        TaskService(authorization, task_store, environment=settings.env.value),
        client,
        formal=FormalScheduleOccurrenceService(
            formal,
            SqlFormalScheduleOccurrences(
                async_sessionmaker(engine, expire_on_commit=False), authorization
            ),
            TemporalScheduleOccurrenceVerifier(client),
        ),
    )


def task_control_activities(
    settings: Settings, engine: AsyncEngine, client: Client | None = None
) -> TaskControlActivities:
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
    deployment = packaged_deployment_catalog(files("gridcrew_temporal_workflows"))
    registry = RegistryService(authorization, SqlRegistryStore.from_engine(engine), deployment)
    values = CheckedTaskAgentInputValues(
        registry,
        artifacts,
        deployed_agent_contracts(),
        deployment,
        source=SqlTaskInputValueSource.from_engine(engine),
    )
    preparer = SqlTaskAgentPreparer(
        sessions,
        authorization,
        execution,
        policies,
        artifacts,
        native_resume=TemporalTaskAgentResumeVerifier(client) if client is not None else None,
        native_restore=TemporalTaskAgentRestoreVerifier(client) if client is not None else None,
        revisions=SqlTaskInputRevisionReader(authorization, values, None),
        output_contract=native_argument_decision_validator().contract
        if settings.runtime_profile == "m3"
        else None,
    )
    agent = SqlTaskAgentControlStore(
        sessions,
        authorization,
        artifacts,
        approval_cancellation=TemporalApprovalCancellationVerifier(client)
        if client is not None
        else None,
    )
    return TaskControlActivities(
        SqlTaskActivityStore(sessions, authorization, agent_preparer=preparer),
        SqlTaskCompensationStore.from_engine(engine, agent_controls=agent),
        agent=TaskAgentControlActivities(agent),
        agent_preparer=preparer,
        agent_checkpoints=SqlTaskAgentCheckpointReader(
            sessions, TemporalTaskAgentCheckpointVerifier(client)
        )
        if client is not None
        else None,
    )
