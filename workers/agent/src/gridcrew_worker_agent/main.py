"""GridCrew Agent Worker entry point."""

from __future__ import annotations

import asyncio

from gridcrew_config import Settings, load_settings
from gridcrew_observability import configure_observability
from gridcrew_temporal_workflows import (
    AGENT_TASK_QUEUE,
    DATA_CONVERTER,
    TASK_WORKFLOW_TASK_QUEUE,
    DigitalEmployeeTaskWorkflow,
    GridCrewPlatformSmokeWorkflow,
    HumanApprovalWorkflow,
    ScheduledEmployeeWorkflow,
)
from temporalio.client import Client
from temporalio.contrib.opentelemetry import TracingInterceptor
from temporalio.worker import Worker


async def run_worker(settings: Settings) -> None:
    observability = configure_observability(settings)
    client = await Client.connect(
        settings.temporal_address,
        namespace=settings.temporal_namespace,
        api_key=settings.temporal_api_key.get_secret_value() if settings.temporal_api_key else None,
        tls=True if settings.temporal_api_key else False,
        data_converter=DATA_CONVERTER,
        interceptors=[TracingInterceptor(observability.tracer)],
    )
    smoke_worker = Worker(
        client,
        task_queue=AGENT_TASK_QUEUE,
        workflows=[GridCrewPlatformSmokeWorkflow],
    )
    workflow_worker = Worker(
        client,
        task_queue=TASK_WORKFLOW_TASK_QUEUE,
        workflows=[DigitalEmployeeTaskWorkflow, HumanApprovalWorkflow, ScheduledEmployeeWorkflow],
    )
    try:
        await asyncio.gather(
            smoke_worker.run(),
            workflow_worker.run(),
        )
    finally:
        observability.shutdown()


def run() -> None:
    asyncio.run(run_worker(load_settings()))
