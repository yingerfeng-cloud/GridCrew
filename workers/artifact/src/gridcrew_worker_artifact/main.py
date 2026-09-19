"""GridCrew Artifact Worker entry point."""

from __future__ import annotations

import asyncio

from gridcrew_config import Settings, load_settings
from gridcrew_object_store import S3ObjectStore
from gridcrew_observability import configure_observability
from gridcrew_temporal_workflows import ARTIFACT_TASK_QUEUE, DATA_CONVERTER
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
    activities = ArtifactActivities(object_store, settings.service_name)
    worker = Worker(
        client,
        task_queue=ARTIFACT_TASK_QUEUE,
        activities=[activities.round_trip_object],
    )
    try:
        await worker.run()
    finally:
        observability.shutdown()


def run() -> None:
    asyncio.run(run_worker(load_settings()))
