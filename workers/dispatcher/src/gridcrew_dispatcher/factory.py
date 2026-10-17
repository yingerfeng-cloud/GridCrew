"""Qualify real evaluation Task starts through current IAM, deployed release and isolation facts."""

from importlib.resources import files

from gridcrew_application import AuthorizationService, ExecutionFactService, IdentityService
from gridcrew_application.dispatch import AssembledTaskStartQualification
from gridcrew_application.task_human_assignments import TaskHumanAssignmentValidator
from gridcrew_config import Settings
from gridcrew_persistence import SqlExecutionFactStore, SqlIdentityStore
from gridcrew_persistence.evaluation_case_inputs import SqlEvaluationActorReader
from gridcrew_persistence.evaluation_task_start import SqlEvaluationTaskStartQualification
from gridcrew_tool_gateway.deployment_catalog import packaged_deployment_catalog
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker


def task_start_qualification(
    settings: Settings, engine: AsyncEngine, authorization: AuthorizationService
) -> AssembledTaskStartQualification:
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    execution = ExecutionFactService(
        authorization,
        SqlExecutionFactStore.from_engine(engine),
        environment=settings.env.value,
        deployment_catalog=packaged_deployment_catalog(files("gridcrew_temporal_workflows")),
    )
    return SqlEvaluationTaskStartQualification(
        sessions,
        authorization,
        execution,
        SqlEvaluationActorReader(sessions),
        TaskHumanAssignmentValidator(
            authorization,
            IdentityService(authorization, SqlIdentityStore.from_engine(engine)),
        ),
    )
