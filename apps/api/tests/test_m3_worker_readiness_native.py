"""Real isolated Temporal pollers only; no SQL, S3, model, or M3 business acceptance."""

import asyncio
import time
from contextlib import AsyncExitStack
from pathlib import Path

import pytest
from gridcrew_api.runtime import InfrastructureRuntime
from gridcrew_contracts import DependencyName, ServiceStatus
from gridcrew_temporal_workflows.worker_profiles import (
    WorkerRole,
    required_worker_queues,
    runtime_worker_identity,
)
from temporalio import activity, workflow
from temporalio.api.enums.v1 import TaskQueueType
from temporalio.client import Client
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import UnsandboxedWorkflowRunner, Worker

from scripts.generate_openapi import generated_settings


@activity.defn(name="gridcrew.tests.queue-profile.no-business-effect")
async def no_effect() -> None:
    pass


@workflow.defn(name="GridCrewQueueProfileObservationOnly")
class PollerOnlyWorkflow:
    @workflow.run
    async def run(self) -> None:
        pass


@pytest.fixture
def temporal_cli_path() -> str:
    binary = Path(".tools/temporal-cli-1.8.3/temporal").resolve()
    assert binary.is_file(), "Use the existing locked local Temporal CLI; no download"
    return str(binary)


@pytest.mark.integration
async def test_native_profile_and_queue_type_are_required_before_m3_readiness(
    temporal_cli_path: str,
) -> None:
    environment = await WorkflowEnvironment.start_local(
        dev_server_existing_path=temporal_cli_path, ui=False, dev_server_log_level="error"
    )
    async with environment, AsyncExitStack() as stack:
        client = environment.client
        runtime = object.__new__(InfrastructureRuntime)
        runtime.settings = generated_settings().model_copy(
            update={"runtime_profile": "core", "temporal_namespace": client.namespace}
        )
        runtime.temporal_client = client

        async def poll(role_client: Client, queue: str, kind: TaskQueueType.ValueType) -> None:
            worker = Worker(
                role_client,
                task_queue=queue,
                workflows=[PollerOnlyWorkflow]
                if kind == TaskQueueType.TASK_QUEUE_TYPE_WORKFLOW
                else [],
                activities=[no_effect] if kind == TaskQueueType.TASK_QUEUE_TYPE_ACTIVITY else [],
                workflow_runner=UnsandboxedWorkflowRunner(),
                max_concurrent_workflow_tasks=1,
                max_concurrent_workflow_task_polls=1,
                max_concurrent_activities=1,
                max_concurrent_activity_task_polls=1,
                max_cached_workflows=0,
            )
            await stack.enter_async_context(worker)

        async def wait_for(expected: dict[DependencyName, ServiceStatus]) -> None:
            deadline = time.monotonic() + 15
            while True:
                result = {s.name: s.status for s in await runtime._worker_statuses()}
                if result == expected:
                    return
                assert time.monotonic() < deadline, f"Native queue state not observed: {result}"
                await asyncio.sleep(0.1)

        roles: tuple[WorkerRole, ...] = ("agent", "tool", "artifact")
        all_ready = {
            name: ServiceStatus.OK
            for name in (
                DependencyName.WORKER_AGENT,
                DependencyName.WORKER_TOOL,
                DependencyName.WORKER_ARTIFACT,
            )
        }
        for role in roles:
            for queue, kind in required_worker_queues("core", role):
                await poll(client, queue, kind)
        await wait_for(all_ready)
        runtime.settings = runtime.settings.model_copy(update={"runtime_profile": "m3"})
        await wait_for({name: ServiceStatus.UNAVAILABLE for name in all_ready})

        missing_activity: tuple[Client, str] | None = None
        for role in roles:
            profiled = await Client.connect(
                client.service_client.config.target_host,
                namespace=client.namespace,
                identity=runtime_worker_identity("m3", role),
            )
            for index, (queue, kind) in enumerate(required_worker_queues("m3", role)):
                if role == "agent" and index == 2:
                    # A real Workflow poller on the cognition name is insufficient:
                    # that queue needs a remote Activity poller.
                    await poll(profiled, queue, TaskQueueType.TASK_QUEUE_TYPE_WORKFLOW)
                    missing_activity = profiled, queue
                else:
                    await poll(profiled, queue, kind)
        await wait_for({**all_ready, DependencyName.WORKER_AGENT: ServiceStatus.UNAVAILABLE})
        assert missing_activity is not None
        await poll(*missing_activity, TaskQueueType.TASK_QUEUE_TYPE_ACTIVITY)
        await wait_for(all_ready)
        assert [item async for item in client.list_workflows()] == []
