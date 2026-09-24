"""GridCrew Artifact Worker entry point."""

from __future__ import annotations

import asyncio

from gridcrew_config import Settings, load_settings
from gridcrew_object_store import S3ObjectStore
from gridcrew_observability import configure_observability
from gridcrew_persistence import SqlTaskActivityStore, create_database_engine
from gridcrew_temporal_workflows import (
    ARTIFACT_TASK_QUEUE,
    DATA_CONVERTER,
    TASK_ARTIFACT_TASK_QUEUE,
)
from temporalio.client import Client
from temporalio.contrib.opentelemetry import TracingInterceptor
from temporalio.worker import Worker

from gridcrew_worker_artifact.activities import ArtifactActivities


async def run_worker(settings: Settings) -> None:
    observability = configure_observability(settings)
    object_store = S3ObjectStore(settings)
    if settings.env.value != "production":
        await asyncio.to_thread(object_store.ensure_bucket)
    client = await Client.connect(
        settings.temporal_address,
        namespace=settings.temporal_namespace,
        api_key=settings.temporal_api_key.get_secret_value() if settings.temporal_api_key else None,
        tls=True if settings.temporal_api_key else False,
        data_converter=DATA_CONVERTER,
        interceptors=[TracingInterceptor(observability.tracer)],
    )
    engine = create_database_engine(settings)
    activities = ArtifactActivities(
        object_store,
        settings.service_name,
        SqlTaskActivityStore.from_engine(engine),
        environment=settings.env.value,
    )
    smoke_worker = Worker(
        client,
        task_queue=ARTIFACT_TASK_QUEUE,
        activities=[activities.round_trip_object],
    )
    task_worker = Worker(
        client,
        task_queue=TASK_ARTIFACT_TASK_QUEUE,
        activities=[
            activities.inspect_task_artifact,
            activities.stage_task_artifact,
            activities.commit_approved_task,
        ],
    )
    try:
        await asyncio.gather(smoke_worker.run(), task_worker.run())
    finally:
        await engine.dispose()
        observability.shutdown()


def run() -> None:
    asyncio.run(run_worker(load_settings()))
