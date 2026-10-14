"""GridCrew Agent Worker entry point."""

from __future__ import annotations

import asyncio
from datetime import timedelta

from gridcrew_config import Settings, load_settings
from gridcrew_observability import configure_observability
from gridcrew_observability.worker_lifecycle import (
    WorkerHealth,
    WorkerHealthServer,
    run_owned_workers,
)
from gridcrew_temporal_workflows import (
    AGENT_TASK_QUEUE,
    DATA_CONVERTER,
    TASK_WORKFLOW_TASK_QUEUE,
    DigitalEmployeeTaskWorkflow,
    GridCrewPlatformSmokeWorkflow,
    HumanApprovalWorkflow,
    ScheduledEmployeeWorkflow,
)
from gridcrew_temporal_workflows.model_execution import COGNITIVE_TASK_QUEUE
from gridcrew_temporal_workflows.runtime_logging import safe_temporal_runtime
from gridcrew_temporal_workflows.worker_health import probe_owned_pollers
from temporalio.api.enums.v1 import TaskQueueType
from temporalio.client import Client
from temporalio.contrib.opentelemetry import TracingInterceptor
from temporalio.worker import Worker

from gridcrew_worker_agent.cognition import CognitiveActivities


async def run_worker(settings: Settings, cognition: CognitiveActivities | None = None) -> None:
    observability = configure_observability(settings)
    try:
        client = await Client.connect(
            settings.temporal_address,
            runtime=safe_temporal_runtime(),
            namespace=settings.temporal_namespace,
            api_key=settings.temporal_api_key.get_secret_value()
            if settings.temporal_api_key
            else None,
            tls=True if settings.temporal_api_key else False,
            data_converter=DATA_CONVERTER,
            # Temporal Schedule has no client parent. Emit real finite SDK
            # markers there too; execution references, not a permanent Span,
            # connect headerless markers and markers after cache eviction.
            interceptors=[
                TracingInterceptor(observability.tracer, always_create_workflow_spans=True)
            ],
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
            client,
            task_queue=TASK_WORKFLOW_TASK_QUEUE,
            workflows=[
                DigitalEmployeeTaskWorkflow,
                HumanApprovalWorkflow,
                ScheduledEmployeeWorkflow,
            ],
            build_id=settings.temporal_worker_build_id,
            max_concurrent_workflow_tasks=settings.worker_max_workflow_tasks,
            max_cached_workflows=settings.worker_max_cached_workflows,
            max_concurrent_workflow_task_polls=min(2, settings.worker_max_workflow_tasks),
            graceful_shutdown_timeout=timedelta(seconds=20),
        )
        workers = [smoke_worker, workflow_worker]
        pollers = [
            (AGENT_TASK_QUEUE, TaskQueueType.TASK_QUEUE_TYPE_WORKFLOW),
            (TASK_WORKFLOW_TASK_QUEUE, TaskQueueType.TASK_QUEUE_TYPE_WORKFLOW),
        ]
        if cognition is not None:
            workers.append(
                Worker(
                    client,
                    task_queue=COGNITIVE_TASK_QUEUE,
                    activities=[cognition.step],
                    max_concurrent_activities=2,
                    max_concurrent_activity_task_polls=2,
                    graceful_shutdown_timeout=timedelta(seconds=20),
                )
            )
            pollers.append((COGNITIVE_TASK_QUEUE, TaskQueueType.TASK_QUEUE_TYPE_ACTIVITY))
        health = WorkerHealth(freshness_seconds=settings.worker_health_probe_interval_seconds + 7)
        health.register_metrics(observability.meter, "agent")

        async def probe() -> bool:
            return await probe_owned_pollers(
                client,
                pollers,
            )

        await run_owned_workers(
            workers,
            health_server=WorkerHealthServer(health, settings.worker_health_port),
            probe=probe,
            probe_interval_seconds=settings.worker_health_probe_interval_seconds,
        )
    finally:
        observability.shutdown()


def run() -> None:
    asyncio.run(run_worker(load_settings()))
