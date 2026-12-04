"""GridCrew Agent Worker entry point."""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack
from datetime import timedelta

from gridcrew_application.evaluation_input_rechecks import HistoricalChatCounters
from gridcrew_application.evaluation_privacy_operations import installed_m1_capture
from gridcrew_config import Settings, load_settings
from gridcrew_config.worker_collectors import load_worker_collectors
from gridcrew_contracts.employee_publications import PUBLICATION_QUEUE
from gridcrew_contracts.evaluation_workflow import EVALUATION_QUEUE
from gridcrew_observability import configure_observability
from gridcrew_observability.activity import ActivityTelemetry
from gridcrew_observability.database import observe_sql_execution
from gridcrew_observability.model import ModelTelemetry
from gridcrew_observability.model_budget import ModelBudgetTelemetry
from gridcrew_observability.privacy_task_starts import task_start_plugins
from gridcrew_observability.privacy_temporal import business_activity_interceptors
from gridcrew_observability.worker_lifecycle import (
    WorkerHealth,
    WorkerHealthServer,
    run_owned_workers,
)
from gridcrew_persistence import DatabaseProbe, create_database_engine
from gridcrew_persistence.worker_collectors import verify_worker_collectors
from gridcrew_temporal_workflows import (
    AGENT_TASK_QUEUE,
    DATA_CONVERTER,
    TASK_WORKFLOW_TASK_QUEUE,
    DigitalEmployeeTaskWorkflow,
    GridCrewPlatformSmokeWorkflow,
    HumanApprovalWorkflow,
    ScheduledEmployeeWorkflow,
)
from gridcrew_temporal_workflows.activity_observation import ActivityObservationInterceptor
from gridcrew_temporal_workflows.employee_publication import EmployeePublicationWorkflow
from gridcrew_temporal_workflows.evaluation import EvaluationWorkflow
from gridcrew_temporal_workflows.model_execution import COGNITIVE_TASK_QUEUE
from gridcrew_temporal_workflows.runtime_logging import safe_temporal_runtime
from gridcrew_temporal_workflows.tracing import GridCrewTracingInterceptor
from gridcrew_temporal_workflows.worker_health import probe_owned_pollers
from gridcrew_temporal_workflows.worker_profiles import (
    runtime_worker_identity,
    worker_profile_prefix,
)
from temporalio.api.enums.v1 import TaskQueueType
from temporalio.client import Client
from temporalio.worker import Worker

from gridcrew_worker_agent.cognition import CognitiveActivities
from gridcrew_worker_agent.employee_publication import (
    _employee_publication_activities,
    employee_publication_activities,
)
from gridcrew_worker_agent.evaluation import _evaluation_activities, evaluation_activities
from gridcrew_worker_agent.evaluation_workflow_poll import observed_workflow_client
from gridcrew_worker_agent.factory import (
    CognitiveBindings,
    _compose_cognitive_activities,
    cognitive_activities,
)
from gridcrew_worker_agent.startup import load_agent_bindings


async def run_worker(
    settings: Settings,
    cognition: CognitiveActivities | None = None,
    *,
    bindings: CognitiveBindings | None = None,
    historical_counters: HistoricalChatCounters | None = None,
) -> None:
    await _run_worker(
        settings, cognition, bindings=bindings, historical_counters=historical_counters
    )


async def _run_worker(
    settings: Settings,
    cognition: CognitiveActivities | None = None,
    *,
    bindings: CognitiveBindings | None = None,
    historical_counters: HistoricalChatCounters | None = None,
    reference_inputs: bool = False,
) -> None:
    if reference_inputs and (
        settings.runtime_profile != "m3" or bindings is None or cognition is not None
    ):
        raise ValueError("Prepared M3 Worker requires its explicit server-owned bindings")
    if cognition is not None and bindings is not None:
        raise ValueError("Provide one server-owned cognition composition")
    if settings.runtime_profile == "m3" and cognition is None and bindings is None:
        raise ValueError("M3 Agent Worker requires explicit cognition bindings")
    manifest = (
        load_worker_collectors(settings.worker_collectors_path)
        if settings.runtime_profile == "m3"
        else None
    )
    if manifest is not None and bindings is None:
        raise ValueError("Worker collector references require explicit cognition bindings")
    observability = configure_observability(settings)
    worker_connections = AsyncExitStack()
    worker_connections.callback(observability.shutdown)
    engine = None
    try:
        if manifest is not None:
            assert bindings is not None
            engine = create_database_engine(settings, observer=observe_sql_execution)
            await verify_worker_collectors(engine, manifest, {"model": bindings.collector})
        client = await Client.connect(
            settings.temporal_address,
            plugins=task_start_plugins(),
            runtime=safe_temporal_runtime(),
            namespace=settings.temporal_namespace,
            # Only an enabled, explicitly composed cognition inventory advertises its
            # binding. Read-only admission can match current account evidence to that
            # actual process without loading model credentials in the API.
            identity=(
                worker_profile_prefix("agent", usage_based=reference_inputs)
                + bindings.inventory.binding_id.hex
                if settings.runtime_profile == "m3"
                and bindings is not None
                and bindings.inventory.calls_enabled
                else runtime_worker_identity(
                    settings.runtime_profile, "agent", usage_based=reference_inputs
                )
            ),
            api_key=settings.temporal_api_key.get_secret_value()
            if settings.temporal_api_key
            else None,
            tls=True if settings.temporal_api_key else False,
            data_converter=DATA_CONVERTER,
            # Temporal Schedule has no client parent. Emit real finite SDK
            # markers there too; execution references, not a permanent Span,
            # connect headerless markers and markers after cache eviction.
            interceptors=[
                GridCrewTracingInterceptor(observability.tracer, always_create_workflow_spans=True)
            ],
        )
        if engine is None:
            engine = create_database_engine(settings, observer=observe_sql_execution)
        owned_capture = installed_m1_capture()
        if owned_capture is not None:
            from gridcrew_worker_agent.evaluation_privacy_namespaces import (
                native_namespace_directory,
            )

            owned_capture.runtime_client_identity(
                client.identity,
                client.namespace,
                namespace_directory=await native_namespace_directory(client),
            )
        database_probe = DatabaseProbe(engine)
        # Read-only exact historical assets are distinct from live sending bindings.
        # Absence stays unknown; never derive an old profile from the current counter.
        if reference_inputs:
            assert bindings is not None
            cognition = _compose_cognitive_activities(
                settings,
                engine,
                client,
                bindings,
                ModelTelemetry(observability.tracer, observability.meter),
                budget_observation=ModelBudgetTelemetry(observability.tracer, observability.meter),
                reference_inputs=True,
            )
        evaluation = (
            _evaluation_activities(
                settings,
                engine,
                client,
                counters=historical_counters,
                usage_based=True,
                closed_task_costs=cognition.closed_task_costs if cognition is not None else None,
            )
            if reference_inputs
            else evaluation_activities(settings, engine, client, counters=historical_counters)
        )
        publication = (
            _employee_publication_activities(
                settings, engine, client, counters=historical_counters, usage_based=True
            )
            if reference_inputs
            else employee_publication_activities(
                settings, engine, client, counters=historical_counters
            )
        )
        if bindings is not None and not reference_inputs:
            cognition = cognitive_activities(
                settings,
                engine,
                client,
                bindings,
                ModelTelemetry(observability.tracer, observability.meter),
                budget_observation=ModelBudgetTelemetry(observability.tracer, observability.meter),
            )
        observation = ActivityObservationInterceptor(
            ActivityTelemetry(observability.tracer, observability.meter)
        )
        smoke_worker = Worker(
            client,
            task_queue=AGENT_TASK_QUEUE,
            workflows=[GridCrewPlatformSmokeWorkflow],
            max_concurrent_workflow_tasks=settings.worker_max_workflow_tasks,
            max_cached_workflows=settings.worker_max_cached_workflows,
            max_concurrent_workflow_task_polls=min(2, settings.worker_max_workflow_tasks),
            graceful_shutdown_timeout=timedelta(seconds=20),
        )
        workflow_worker = Worker(
            await worker_connections.enter_async_context(observed_workflow_client(client)),
            task_queue=TASK_WORKFLOW_TASK_QUEUE,
            workflows=[
                DigitalEmployeeTaskWorkflow,
                HumanApprovalWorkflow,
                ScheduledEmployeeWorkflow,
                EvaluationWorkflow,
                EmployeePublicationWorkflow,
            ],
            build_id=settings.temporal_worker_build_id,
            max_concurrent_workflow_tasks=settings.worker_max_workflow_tasks,
            max_cached_workflows=settings.worker_max_cached_workflows,
            max_concurrent_workflow_task_polls=min(2, settings.worker_max_workflow_tasks),
            graceful_shutdown_timeout=timedelta(seconds=20),
        )
        evaluation_worker = Worker(
            client,
            task_queue=EVALUATION_QUEUE,
            activities=[evaluation.observe, evaluation.close, evaluation.save],
            interceptors=[observation],
            max_concurrent_activities=1,
            max_concurrent_activity_task_polls=1,
            graceful_shutdown_timeout=timedelta(seconds=20),
        )
        publication_worker = Worker(
            client,
            task_queue=PUBLICATION_QUEUE,
            activities=[publication.publish],
            interceptors=[observation],
            max_concurrent_activities=1,
            max_concurrent_activity_task_polls=1,
            graceful_shutdown_timeout=timedelta(seconds=20),
        )
        workers = [smoke_worker, workflow_worker, evaluation_worker, publication_worker]
        pollers = [
            (AGENT_TASK_QUEUE, TaskQueueType.TASK_QUEUE_TYPE_WORKFLOW),
            (TASK_WORKFLOW_TASK_QUEUE, TaskQueueType.TASK_QUEUE_TYPE_WORKFLOW),
            (EVALUATION_QUEUE, TaskQueueType.TASK_QUEUE_TYPE_ACTIVITY),
            (PUBLICATION_QUEUE, TaskQueueType.TASK_QUEUE_TYPE_ACTIVITY),
        ]
        if cognition is not None:
            workers.append(
                Worker(
                    client,
                    task_queue=COGNITIVE_TASK_QUEUE,
                    activities=[cognition.step],
                    interceptors=business_activity_interceptors(observation),
                    max_concurrent_activities=2,
                    max_concurrent_activity_task_polls=2,
                    graceful_shutdown_timeout=timedelta(seconds=20),
                )
            )
            pollers.append((COGNITIVE_TASK_QUEUE, TaskQueueType.TASK_QUEUE_TYPE_ACTIVITY))
        health = WorkerHealth(freshness_seconds=settings.worker_health_probe_interval_seconds + 7)
        health.register_metrics(observability.meter, "agent")

        async def probe() -> bool:
            if database_probe is not None and not (await database_probe.check()).available:
                return False
            return await probe_owned_pollers(client, pollers)

        await run_owned_workers(
            workers,
            health_server=WorkerHealthServer(health, settings.worker_health_port),
            probe=probe,
            probe_interval_seconds=settings.worker_health_probe_interval_seconds,
        )
    finally:
        try:
            if cognition is not None:
                await cognition.aclose()
        finally:
            try:
                if engine is not None:
                    await engine.dispose()
            finally:
                await worker_connections.aclose()


async def run_configured_worker(settings: Settings) -> None:
    if settings.runtime_profile == "core":
        await run_worker(settings)
        return
    configured = await load_agent_bindings(settings)
    await run_worker(
        settings,
        bindings=configured.cognition,
        historical_counters=configured.historical_counters,
    )


def run() -> None:
    asyncio.run(run_configured_worker(load_settings()))
