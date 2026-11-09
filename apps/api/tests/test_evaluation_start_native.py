"""Real local CLI/ten native pollers; SQL, IAM, account/price and funding are software ports.

No Workflow, model, connector, PostgreSQL, S3, Docker or actual evaluation is started.
"""

import asyncio
import time
from contextlib import AsyncExitStack
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from gridcrew_api.runtime import InfrastructureRuntime
from gridcrew_contracts import DependencyName, DependencyStatus, ServiceStatus
from gridcrew_persistence.models import Task
from gridcrew_temporal_workflows.worker_profiles import (
    WorkerRole,
    required_worker_queues,
    runtime_worker_identity,
)
from temporalio.api.enums.v1 import TaskQueueType
from temporalio.client import Client
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import UnsandboxedWorkflowRunner, Worker

from apps.api.tests.test_m3_worker_readiness_native import PollerOnlyWorkflow, no_effect
from tests.fixtures.m3_evaluation_start import EvaluationStartFixture


@pytest.fixture
def temporal_cli_path() -> str:
    binary = Path(".tools/temporal-cli-1.8.3/temporal").resolve()
    assert binary.is_file()
    return str(binary)


@pytest.mark.integration
async def test_real_profiled_inventory_binding_admits_and_recovers_one_software_assignment(
    monkeypatch: pytest.MonkeyPatch,
    temporal_cli_path: str,
) -> None:
    f = EvaluationStartFixture(monkeypatch)
    environment = await WorkflowEnvironment.start_local(
        dev_server_existing_path=temporal_cli_path, ui=False, dev_server_log_level="error"
    )
    async with environment, AsyncExitStack() as stack:
        client = environment.client
        reader = object.__new__(InfrastructureRuntime)
        reader.settings = f.runtime.settings.model_copy(
            update={"temporal_namespace": client.namespace}
        )
        reader.temporal_client = client
        f.runtime.temporal_client = client

        async def dependencies() -> list[DependencyStatus]:
            return [
                DependencyStatus(name=n, status=ServiceStatus.OK)
                for n in (DependencyName.POSTGRESQL, DependencyName.S3, DependencyName.TEMPORAL)
            ] + await reader._worker_statuses()

        f.runtime.dependencies = dependencies
        roles: tuple[WorkerRole, ...] = ("agent", "tool", "artifact")
        for role in roles:
            profiled = await Client.connect(
                client.service_client.config.target_host,
                namespace=client.namespace,
                identity=f"gridcrew-m3-agent:{f.inventory.binding_id.hex}"
                if role == "agent"
                else runtime_worker_identity("m3", role),
            )
            for queue, kind in required_worker_queues("m3", role):
                await stack.enter_async_context(
                    Worker(
                        profiled,
                        task_queue=queue,
                        workflows=[PollerOnlyWorkflow]
                        if kind == TaskQueueType.TASK_QUEUE_TYPE_WORKFLOW
                        else [],
                        activities=[no_effect]
                        if kind == TaskQueueType.TASK_QUEUE_TYPE_ACTIVITY
                        else [],
                        workflow_runner=UnsandboxedWorkflowRunner(),
                        max_cached_workflows=0,
                        max_concurrent_workflow_tasks=1,
                        max_concurrent_workflow_task_polls=1,
                        max_concurrent_activities=1,
                        max_concurrent_activity_task_polls=1,
                    )
                )
        deadline = time.monotonic() + 15
        while not all(s.status == ServiceStatus.OK for s in await dependencies()):
            assert time.monotonic() < deadline
            await asyncio.sleep(0.1)
        receipt = await f.writer.create(f.subject, f.request_run, "native-profiled-inventory")
        assert len(receipt.tasks) == len(f.rows[Task]) == 180
        assert f.admissions == 2
        # Retrying an existing committed assignment does not need a currently live sender.
        f.runtime.dependencies = AsyncMock(side_effect=AssertionError("replay probed dispatch"))
        assert (
            await f.writer.create(f.subject, f.request_run, "native-profiled-inventory") == receipt
        )
        assert f.admissions == 2
        assert [item async for item in client.list_workflows()] == []
