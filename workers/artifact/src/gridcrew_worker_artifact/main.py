"""GridCrew Artifact Worker entry point."""

from __future__ import annotations

import asyncio
from datetime import timedelta

from gridcrew_application.evaluation_privacy_operations import installed_m1_capture
from gridcrew_config import Settings, load_settings
from gridcrew_config.worker_collectors import load_worker_collectors
from gridcrew_object_store import ObjectStoreProbe, S3ObjectStore
from gridcrew_observability import configure_observability
from gridcrew_observability.activity import ActivityTelemetry
from gridcrew_observability.database import observe_sql_execution
from gridcrew_observability.privacy_task_starts import task_start_plugins
from gridcrew_observability.privacy_temporal import business_activity_interceptors
from gridcrew_observability.worker_lifecycle import (
    WorkerHealth,
    WorkerHealthServer,
    run_owned_workers,
)
from gridcrew_persistence import DatabaseProbe, SqlTaskActivityStore, create_database_engine
from gridcrew_persistence.decision_reading import decision_collector, decision_uses_observed_usage
from gridcrew_persistence.worker_collectors import verify_worker_collectors
from gridcrew_temporal_workflows import (
    ARTIFACT_TASK_QUEUE,
    DATA_CONVERTER,
    TASK_ARTIFACT_TASK_QUEUE,
)
from gridcrew_temporal_workflows.activity_observation import ActivityObservationInterceptor
from gridcrew_temporal_workflows.runtime_logging import safe_temporal_runtime
from gridcrew_temporal_workflows.tracing import GridCrewTracingInterceptor
from gridcrew_temporal_workflows.worker_health import probe_owned_pollers
from gridcrew_temporal_workflows.worker_profiles import runtime_worker_identity
from temporalio.api.enums.v1 import TaskQueueType
from temporalio.client import Client
from temporalio.worker import Worker

from gridcrew_worker_artifact.activities import ArtifactActivities
from gridcrew_worker_artifact.delivery_factory import DeliveryBindings, delivery_activities
from gridcrew_worker_artifact.startup import load_delivery_bindings


async def run_worker(
    settings: Settings, *, delivery_bindings: DeliveryBindings | None = None
) -> None:
    if settings.runtime_profile == "m3" and delivery_bindings is None:
        raise ValueError("M3 Artifact Worker requires explicit delivery bindings")
    manifest = (
        load_worker_collectors(settings.worker_collectors_path)
        if settings.runtime_profile == "m3"
        else None
    )
    observability = configure_observability(settings)
    engine = None
    try:
        engine = create_database_engine(settings, observer=observe_sql_execution)
        if manifest is not None:
            assert delivery_bindings is not None
            model = decision_collector(delivery_bindings.decisions)
            await verify_worker_collectors(
                engine,
                manifest,
                {
                    "model": model,
                    "capability": delivery_bindings.capability_collector or model,
                    "delivery": delivery_bindings.collector,
                },
            )
        object_store = S3ObjectStore(settings)
        if settings.env.value != "production":
            await asyncio.to_thread(object_store.ensure_bucket)
        client = await Client.connect(
            settings.temporal_address,
            plugins=task_start_plugins(),
            runtime=safe_temporal_runtime(),
            namespace=settings.temporal_namespace,
            identity=runtime_worker_identity(
                settings.runtime_profile,
                "artifact",
                usage_based=delivery_bindings is not None
                and decision_uses_observed_usage(delivery_bindings.decisions),
            ),
            api_key=settings.temporal_api_key.get_secret_value()
            if settings.temporal_api_key
            else None,
            tls=True if settings.temporal_api_key else False,
            data_converter=DATA_CONVERTER,
            interceptors=[GridCrewTracingInterceptor(observability.tracer)],
        )
        activities = ArtifactActivities(
            object_store,
            settings.service_name,
            SqlTaskActivityStore.from_engine(engine),
            environment=settings.env.value,
        )
        observation = ActivityObservationInterceptor(
            ActivityTelemetry(observability.tracer, observability.meter)
        )
        delivery = (
            delivery_activities(settings, engine, client, delivery_bindings)
            if delivery_bindings is not None
            else None
        )
        smoke_worker = Worker(
            client,
            task_queue=ARTIFACT_TASK_QUEUE,
            activities=[activities.round_trip_object],
            interceptors=[observation],
            max_concurrent_activities=settings.worker_max_activities,
            max_concurrent_activity_task_polls=min(2, settings.worker_max_activities),
            graceful_shutdown_timeout=timedelta(seconds=20),
        )
        task_worker = Worker(
            client,
            task_queue=TASK_ARTIFACT_TASK_QUEUE,
            activities=[
                activities.inspect_task_artifact,
                activities.stage_task_artifact,
                activities.commit_approved_task,
                *([delivery.deliver] if delivery is not None else []),
            ],
            interceptors=business_activity_interceptors(observation),
            max_concurrent_activities=settings.worker_max_activities,
            max_concurrent_activity_task_polls=min(2, settings.worker_max_activities),
            graceful_shutdown_timeout=timedelta(seconds=20),
        )
        health = WorkerHealth(freshness_seconds=settings.worker_health_probe_interval_seconds + 7)
        health.register_metrics(observability.meter, "artifact")
        owned_capture = installed_m1_capture()
        if owned_capture is not None:
            owned_capture.runtime_client_identity(client.identity, client.namespace)
        database_probe = DatabaseProbe(engine)
        storage_probe = ObjectStoreProbe(object_store)
        # A timed-out SDK thread continues for its own bounded S3 timeout. Reuse
        # it rather than spawning overlapping probes on every observation.
        storage_check: asyncio.Task[bool] | None = None

        async def check_storage() -> bool:
            return (await asyncio.to_thread(storage_probe.check)).available

        async def probe() -> bool:
            nonlocal storage_check
            if not (await database_probe.check()).available:
                return False
            if storage_check is None or storage_check.done():
                storage_check = asyncio.create_task(check_storage())
            if not await asyncio.shield(storage_check):
                return False
            return await probe_owned_pollers(
                client,
                [
                    (ARTIFACT_TASK_QUEUE, TaskQueueType.TASK_QUEUE_TYPE_ACTIVITY),
                    (TASK_ARTIFACT_TASK_QUEUE, TaskQueueType.TASK_QUEUE_TYPE_ACTIVITY),
                ],
            )

        try:
            await run_owned_workers(
                [smoke_worker, task_worker],
                health_server=WorkerHealthServer(health, settings.worker_health_port),
                probe=probe,
                probe_interval_seconds=settings.worker_health_probe_interval_seconds,
            )
        finally:
            if storage_check is not None:
                await storage_check
    finally:
        try:
            if engine is not None:
                await engine.dispose()
        finally:
            observability.shutdown()


async def run_configured_worker(settings: Settings) -> None:
    if settings.runtime_profile == "core":
        await run_worker(settings)
        return
    bindings = await load_delivery_bindings(settings)
    await run_worker(settings, delivery_bindings=bindings)


def run() -> None:
    asyncio.run(run_configured_worker(load_settings()))
