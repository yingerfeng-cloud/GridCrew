"""Qualify real evaluation Task starts through current IAM, deployed release and isolation facts."""

from functools import partial
from importlib.resources import files

from gridcrew_application import (
    AuthorizationService,
    ExecutionFactService,
    IdentityService,
    TaskService,
)
from gridcrew_application.connector_environments import ConnectorEnvironmentService
from gridcrew_application.dispatch import AssembledTaskStartQualification
from gridcrew_application.evaluation_observers import pinned_evaluation_rules
from gridcrew_application.evaluation_results import EvaluationResultAccess
from gridcrew_application.evaluation_run_queries import EvaluationRunQueryService
from gridcrew_application.evaluation_workflow import EvaluationWorkflowAuthority
from gridcrew_application.registry import RegistryService
from gridcrew_application.task_human_assignments import TaskHumanAssignmentValidator
from gridcrew_config import Settings
from gridcrew_persistence import SqlExecutionFactStore, SqlIdentityStore, SqlTaskStore
from gridcrew_persistence.connector_environments import SqlConnectorEnvironmentStore
from gridcrew_persistence.employee_publication_factory import (
    PreparedReferencePublicationComposition,
    SqlPublicationComposition,
)
from gridcrew_persistence.evaluation_case_inputs import SqlEvaluationActorReader
from gridcrew_persistence.evaluation_run_queries import SqlEvaluationRunQueries
from gridcrew_persistence.evaluation_task_start import SqlEvaluationTaskStartQualification
from gridcrew_persistence.formal_task_start import (
    SqlAssembledTaskStartQualification,
    SqlFormalTaskStartQualification,
)
from gridcrew_persistence.registry import SqlRegistryStore
from gridcrew_persistence.sandbox_task_start import SqlSandboxTaskStartQualification
from gridcrew_tool_gateway.connector_credentials import SyntheticConnectorCredentials
from gridcrew_tool_gateway.connector_target_configuration import load_connector_targets
from gridcrew_tool_gateway.deployment_catalog import packaged_deployment_catalog
from gridcrew_tool_gateway.evaluation_journals import GatewayEvaluationJournalReader
from gridcrew_tool_gateway.registry_diagnostic_authority import RegistryDiagnosticAuthority
from gridcrew_tool_gateway.service_journals import ReadOnlyJournalGateway
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from gridcrew_dispatcher.sandbox_factory import sandbox_task_service


def publication_composition(
    settings: Settings,
    engine: AsyncEngine,
    authorization: AuthorizationService,
    *,
    usage_based: bool = False,
) -> SqlPublicationComposition:
    if usage_based is True:
        return PreparedReferencePublicationComposition(
            engine,
            authorization,
            packaged_deployment_catalog(files("gridcrew_temporal_workflows")),
            load_connector_targets(settings.connector_target_manifest_path),
            enabled=True,
        )
    return SqlPublicationComposition(
        engine,
        authorization,
        packaged_deployment_catalog(files("gridcrew_temporal_workflows")),
        load_connector_targets(settings.connector_target_manifest_path),
    )


def evaluation_workflow_authority(
    settings: Settings,
    engine: AsyncEngine,
    authorization: AuthorizationService,
    *,
    usage_based: bool = False,
) -> EvaluationWorkflowAuthority:
    queries = EvaluationRunQueryService(
        authorization,
        TaskService(
            authorization, SqlTaskStore.from_engine(engine), environment=settings.env.value
        ),
        SqlEvaluationRunQueries.from_engine(engine),
    )
    return EvaluationWorkflowAuthority(
        EvaluationResultAccess(authorization, queries),
        partial(pinned_evaluation_rules, usage_based=True)
        if usage_based is True
        else pinned_evaluation_rules,
        environment=settings.env.value,
    )


def task_start_qualification(
    settings: Settings,
    engine: AsyncEngine,
    authorization: AuthorizationService,
    *,
    usage_based: bool = False,
) -> AssembledTaskStartQualification:
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    catalog = packaged_deployment_catalog(files("gridcrew_temporal_workflows"))
    targets = load_connector_targets(settings.connector_target_manifest_path)
    registry = RegistryService(authorization, SqlRegistryStore.from_engine(engine), catalog)
    environments = ConnectorEnvironmentService(
        authorization,
        SqlConnectorEnvironmentStore.from_engine(engine),
        registry,
        targets,
    )
    execution = ExecutionFactService(
        authorization,
        SqlExecutionFactStore.from_engine(engine),
        environment=settings.env.value,
        deployment_catalog=catalog,
    )
    humans = TaskHumanAssignmentValidator(
        authorization,
        IdentityService(authorization, SqlIdentityStore.from_engine(engine)),
    )
    evaluation = SqlEvaluationTaskStartQualification(
        sessions,
        authorization,
        execution,
        SqlEvaluationActorReader(sessions),
        humans,
        GatewayEvaluationJournalReader(
            ReadOnlyJournalGateway(
                RegistryDiagnosticAuthority(authorization, registry, environments),
                SyntheticConnectorCredentials(targets),
            ),
            environments,
        ),
        current_rules=partial(pinned_evaluation_rules, usage_based=True)
        if usage_based is True
        else pinned_evaluation_rules,
    )
    return SqlAssembledTaskStartQualification(
        sessions,
        evaluation,
        SqlFormalTaskStartQualification(sessions, authorization, execution, humans),
        sandbox=SqlSandboxTaskStartQualification(
            sessions,
            sandbox_task_service(
                settings, engine, authorization, registry, environments, catalog, humans
            ),
        ),
    )
