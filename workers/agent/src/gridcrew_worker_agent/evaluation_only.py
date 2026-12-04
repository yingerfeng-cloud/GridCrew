"""Explicit post-business evaluation host; no cognition or model credential loading.

This uses the existing Temporal evaluation workflow and its original authority.
Starting this host does not assert that business sources have been sealed: the
normal source readers and privacy witness must independently establish that fact.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Protocol

from gridcrew_application import AuthorizationSubject, InvalidMutation
from gridcrew_application.evaluation_input_rechecks import HistoricalChatCounters
from gridcrew_application.model_cost_collection import ClosedTaskCostCollector
from gridcrew_config import Settings
from gridcrew_config.worker_collectors import load_worker_collectors
from gridcrew_contracts.evaluation_workflow import EVALUATION_QUEUE, EVALUATION_WORKFLOW_QUEUE
from gridcrew_observability import configure_observability
from gridcrew_observability.activity import ActivityTelemetry
from gridcrew_observability.database import observe_sql_execution
from gridcrew_observability.worker_lifecycle import (
    WorkerHealth,
    WorkerHealthServer,
    run_owned_workers,
)
from gridcrew_persistence import DatabaseProbe, create_database_engine
from gridcrew_persistence.worker_collectors import verify_worker_collectors
from gridcrew_temporal_workflows import DATA_CONVERTER
from gridcrew_temporal_workflows.activity_observation import ActivityObservationInterceptor
from gridcrew_temporal_workflows.evaluation import EvaluationWorkflow
from gridcrew_temporal_workflows.runtime_logging import safe_temporal_runtime
from gridcrew_temporal_workflows.tracing import GridCrewTracingInterceptor
from gridcrew_temporal_workflows.worker_health import probe_owned_pollers
from temporalio.api.enums.v1 import TaskQueueType
from temporalio.client import Client
from temporalio.worker import Worker

from gridcrew_worker_agent.evaluation import _evaluation_activities


class EvaluationClosureGuard(Protocol):
    """Server composition of current native closure and protected sealed sources.

    Implementations must check the original full assignment and owned process
    closure, not a caller-provided complete flag. The witness rechecks the sources
    independently at adjudication; this guard prevents premature queue polling.
    """

    async def require_closed(self, client: Client) -> object:
        """Raise on missing closure; successful verification must return None."""
        ...


async def run_evaluation_only_worker(
    settings: Settings,
    collector: AuthorizationSubject,
    closed_task_costs: ClosedTaskCostCollector,
    *,
    closure_guard: EvaluationClosureGuard | None = None,
    counters: HistoricalChatCounters | None = None,
    enabled: bool = False,
) -> None:
    """Poll only evaluation queues, using an explicitly composed original ledger.

    The collector is checked against current versioned service references before
    connecting to Temporal. This entry never resolves live model targets, starts
    calibration, or loads a model credential. It has no CLI or automatic fallback
    from the business Worker; the controlled runtime must select it explicitly.
    """
    if enabled is not True or settings.runtime_profile != "m3":
        raise InvalidMutation("Post-business evaluation requires its explicit M3 host")
    if closed_task_costs is None or not callable(getattr(closed_task_costs, "collect", None)):
        raise InvalidMutation("Post-business evaluation requires original closed Task accounting")
    if closure_guard is None or not callable(getattr(closure_guard, "require_closed", None)):
        raise InvalidMutation("Post-business evaluation requires its source closure verifier")
    manifest = load_worker_collectors(settings.worker_collectors_path)
    if manifest is None:
        raise InvalidMutation("Post-business evaluation requires current collector references")

    observability = configure_observability(settings)
    engine = None
    try:
        engine = create_database_engine(settings, observer=observe_sql_execution)
        await verify_worker_collectors(engine, manifest, {"model": collector})
        client = await Client.connect(
            settings.temporal_address,
            runtime=safe_temporal_runtime(),
            namespace=settings.temporal_namespace,
            # Deliberately distinct from a live cognition inventory advertisement.
            identity="gridcrew.m3.evaluation-only.v1",
            api_key=settings.temporal_api_key.get_secret_value()
            if settings.temporal_api_key
            else None,
            tls=True if settings.temporal_api_key else False,
            data_converter=DATA_CONVERTER,
            interceptors=[
                GridCrewTracingInterceptor(observability.tracer, always_create_workflow_spans=True)
            ],
        )
        # Shared original Workflow queue: do not begin polling it while business
        # work or its source capture remains active. A JSON/bool is not a guard.
        if await closure_guard.require_closed(client) is not None:
            raise InvalidMutation("Post-business closure verifier returned an invalid result")
        evaluation = _evaluation_activities(
            settings,
            engine,
            client,
            counters=counters,
            usage_based=True,
            closed_task_costs=closed_task_costs,
        )
        observation = ActivityObservationInterceptor(
            ActivityTelemetry(observability.tracer, observability.meter)
        )
        workers = [
            Worker(
                client,
                task_queue=EVALUATION_WORKFLOW_QUEUE,
                workflows=[EvaluationWorkflow],
                build_id=settings.temporal_worker_build_id,
                max_concurrent_workflow_tasks=settings.worker_max_workflow_tasks,
                max_cached_workflows=settings.worker_max_cached_workflows,
                max_concurrent_workflow_task_polls=min(2, settings.worker_max_workflow_tasks),
                graceful_shutdown_timeout=timedelta(seconds=20),
            ),
            Worker(
                client,
                task_queue=EVALUATION_QUEUE,
                activities=[evaluation.observe, evaluation.close, evaluation.save],
                interceptors=[observation],
                max_concurrent_activities=1,
                max_concurrent_activity_task_polls=1,
                graceful_shutdown_timeout=timedelta(seconds=20),
            ),
        ]
        pollers = [
            (EVALUATION_WORKFLOW_QUEUE, TaskQueueType.TASK_QUEUE_TYPE_WORKFLOW),
            (EVALUATION_QUEUE, TaskQueueType.TASK_QUEUE_TYPE_ACTIVITY),
        ]
        database_probe = DatabaseProbe(engine)
        health = WorkerHealth(freshness_seconds=settings.worker_health_probe_interval_seconds + 7)
        health.register_metrics(observability.meter, "agent")

        async def probe() -> bool:
            return (await database_probe.check()).available and await probe_owned_pollers(
                client, pollers
            )

        await run_owned_workers(
            workers,
            health_server=WorkerHealthServer(health, settings.worker_health_port),
            probe=probe,
            probe_interval_seconds=settings.worker_health_probe_interval_seconds,
        )
    finally:
        try:
            if engine is not None:
                await engine.dispose()
        finally:
            observability.shutdown()
