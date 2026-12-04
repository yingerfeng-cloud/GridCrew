"""Actual SDK runtime-fatal process probe; no GridCrew business facts/results."""

from __future__ import annotations

import asyncio
import json
import threading
from concurrent.futures import BrokenExecutor, ThreadPoolExecutor
from datetime import timedelta

from gridcrew_config import load_settings
from gridcrew_observability import configure_observability
from gridcrew_observability.worker_lifecycle import (
    WorkerHealth,
    WorkerHealthServer,
    run_owned_workers,
)
from gridcrew_temporal_workflows.runtime_logging import safe_temporal_runtime
from gridcrew_temporal_workflows.worker_health import probe_owned_pollers
from opentelemetry.sdk.resources import Resource
from temporalio import activity
from temporalio.api.enums.v1 import TaskQueueType
from temporalio.client import Client
from temporalio.worker import Worker

from tests.integration.m2_worker_lifecycle_probe import (
    OwnedDrainActivity,
    OwnedDrainWorkflow,
    OwnedExecutorFatalWorkflow,
)


class OwnedBrokenActivity:
    def __init__(self) -> None:
        self.initializer_called = threading.Event()
        self.body_called = threading.Event()

    def initialize_thread(self) -> None:
        self.initializer_called.set()
        raise RuntimeError("protected-body-marker-owned-executor-initializer")

    @activity.defn(name="GridCrewS6OwnedBrokenExecutorActivity")
    def run(self) -> str:
        self.body_called.set()
        raise AssertionError("Broken executor must never run this Activity body")


async def run() -> None:
    settings = load_settings()
    telemetry = configure_observability(settings)
    native_failure: list[BaseException] = []
    broken, sibling_activity = OwnedBrokenActivity(), OwnedDrainActivity()
    stop = asyncio.Event()
    executor = ThreadPoolExecutor(max_workers=1, initializer=broken.initialize_thread)
    health = WorkerHealth(freshness_seconds=8)
    health.register_metrics(telemetry.meter, "tool")
    client = await Client.connect(
        settings.temporal_address,
        namespace=settings.temporal_namespace,
        runtime=safe_temporal_runtime(),
    )
    queue = settings.temporal_namespace + "-fatal"
    sibling_queue = settings.temporal_namespace + "-sibling"

    async def fatal(error: BaseException) -> None:
        # The SDK invokes this for its real BrokenExecutor fatal queue. Release
        # only the actual owned sibling Activity, not a fake completion/result.
        native_failure.append(error)
        assert isinstance(error.__cause__, BrokenExecutor) and sibling_activity.started.is_set()
        sibling_activity.release.set()

    primary = Worker(
        client,
        task_queue=queue,
        workflows=[OwnedExecutorFatalWorkflow],
        activities=[broken.run],
        activity_executor=executor,
        on_fatal_error=fatal,
        graceful_shutdown_timeout=timedelta(seconds=20),
    )
    sibling = Worker(
        client,
        task_queue=sibling_queue,
        workflows=[OwnedDrainWorkflow],
        activities=[sibling_activity.run],
        graceful_shutdown_timeout=timedelta(seconds=20),
    )

    async def probe() -> bool:
        return await probe_owned_pollers(
            client,
            [
                (queue, TaskQueueType.TASK_QUEUE_TYPE_WORKFLOW),
                (queue, TaskQueueType.TASK_QUEUE_TYPE_ACTIVITY),
                (sibling_queue, TaskQueueType.TASK_QUEUE_TYPE_WORKFLOW),
                (sibling_queue, TaskQueueType.TASK_QUEUE_TYPE_ACTIVITY),
            ],
        )

    managed = asyncio.create_task(
        run_owned_workers(
            [primary, sibling],
            stop=stop,
            health_server=WorkerHealthServer(health, settings.worker_health_port),
            probe=probe,
            probe_interval_seconds=0.1,
        )
    )
    try:
        async with asyncio.timeout(15):
            while not health.ready:
                if managed.done():
                    await managed
                await asyncio.sleep(0.05)
        assert await asyncio.to_thread(telemetry.meter_provider.force_flush, timeout_millis=5000)
        print(
            "S6_SDK_RUNNING_METADATA "
            + json.dumps(
                {
                    "instance_id": Resource.create().attributes["service.instance.id"],
                    "native_pollers_ready": health.ready,
                },
                sort_keys=True,
            ),
            flush=True,
        )
        await managed
        raise AssertionError("A real broken executor must fail the native Worker process")
    except RuntimeError as error:
        assert len(native_failure) == 1 and native_failure[0] is error
        assert isinstance(error.__cause__, BrokenExecutor)
        assert primary.is_shutdown and sibling.is_shutdown
        assert not primary.is_running and not sibling.is_running
        assert health.phase == "failed" and not health.ready and not stop.is_set()
        assert broken.initializer_called.is_set() and not broken.body_called.is_set()
        assert sibling_activity.started.is_set() and sibling_activity.completed
        print(
            "S6_SDK_RUNTIME_FATAL_EVIDENCE "
            + json.dumps(
                {
                    "error_type": type(error).__name__,
                    "cause_type": type(error.__cause__).__name__,
                    "original_error_identity_preserved": native_failure[0] is error,
                    "primary_shutdown": primary.is_shutdown,
                    "sibling_shutdown": sibling.is_shutdown,
                    "primary_running": primary.is_running,
                    "sibling_running": sibling.is_running,
                    "health_phase": health.phase,
                    "health_ready": health.ready,
                    "stop_signal_requested": stop.is_set(),
                    "initializer_called": broken.initializer_called.is_set(),
                    "activity_body_called": broken.body_called.is_set(),
                    "sibling_activity_started": sibling_activity.started.is_set(),
                    "sibling_activity_completed": sibling_activity.completed,
                },
                sort_keys=True,
            ),
            flush=True,
        )
        raise
    finally:
        # A failed probe also drains only its own Workers before process exit.
        sibling_activity.release.set()
        if not managed.done():
            stop.set()
            await asyncio.wait_for(managed, 35)
        executor.shutdown(wait=True)
        telemetry.shutdown()


if __name__ == "__main__":
    asyncio.run(run())
