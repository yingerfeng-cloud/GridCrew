"""Real entry points, native pollers, Collector and normal process stop signals."""

from __future__ import annotations

import asyncio
import os
import socket
import sys
from contextlib import AsyncExitStack, closing
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
import pytest
from google.protobuf.duration_pb2 import Duration
from gridcrew_contracts import SmokeWorkflowInput
from gridcrew_observability import parse_gridcrew_metrics
from gridcrew_observability.worker_lifecycle import (
    WorkerHealth,
    WorkerHealthServer,
    run_owned_workers,
)
from gridcrew_temporal_workflows import (
    AGENT_TASK_QUEUE,
    DATA_CONVERTER,
    GridCrewPlatformSmokeWorkflow,
)
from gridcrew_temporal_workflows.worker_health import probe_owned_pollers
from temporalio.api.enums.v1 import TaskQueueType
from temporalio.api.workflowservice.v1 import DescribeNamespaceRequest, RegisterNamespaceRequest
from temporalio.client import Client
from temporalio.service import RPCError, RPCStatusCode
from temporalio.worker import Replayer, Worker

from tests.integration.m2_worker_lifecycle_probe import OwnedDrainActivity, OwnedDrainWorkflow

ROOT = Path(__file__).resolve().parents[2]
ROLES = ("agent", "tool", "artifact")


def _unused_loopback_port() -> int:
    with closing(socket.socket()) as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


@dataclass
class OwnedProcess:
    role: str
    process: asyncio.subprocess.Process
    port: int
    output: bytearray = field(default_factory=bytearray)
    reader: asyncio.Task[None] | None = None

    async def read_output(self) -> None:
        assert self.process.stdout is not None
        while chunk := await self.process.stdout.read(4096):
            self.output.extend(chunk)
            if len(self.output) > 256 * 1024:
                raise RuntimeError("Owned Worker output exceeded the bounded test buffer")

    async def stop(self) -> None:
        if self.process.returncode is None:
            self.process.terminate()
            try:
                await asyncio.wait_for(self.process.wait(), 45)
            except TimeoutError:
                # This is a failed test cleanup, not a successful graceful drain.
                self.process.kill()
                await self.process.wait()
                raise AssertionError(f"{self.role} did not drain its own process") from None
        if self.reader is not None:
            await self.reader


def _environment(role: str, namespace: str, port: int) -> dict[str, str]:
    # Propagate only runtime/toolchain variables and the dependencies this role
    # actually needs, never the runner's unrelated OIDC/bootstrap credentials.
    inherited = {
        name: value
        for name, value in os.environ.items()
        if name in {"PATH", "SYSTEMROOT", "TMPDIR", "PYTHONPATH", "VIRTUAL_ENV", "LANG"}
    }
    return {
        **inherited,
        # Also disables macOS system proxy discovery in urllib/botocore. Every
        # dependency here is the explicitly owned loopback test service.
        "NO_PROXY": "127.0.0.1,localhost,::1",
        "no_proxy": "127.0.0.1,localhost,::1",
        "GRIDCREW_ENV": "test",
        "GRIDCREW_ENV_FILE": str(ROOT / ".not-present-s6-worker-env"),
        "GRIDCREW_SERVICE_NAME": f"gridcrew-worker-{role}",
        "GRIDCREW_DATABASE_URL": (
            os.environ["GRIDCREW_TEST_APP_DATABASE_URL"]
            if role != "agent"
            else "postgresql+asyncpg://unused/unused"
        ),
        "GRIDCREW_TEMPORAL_ADDRESS": os.environ["GRIDCREW_TEST_TEMPORAL_ADDRESS"],
        "GRIDCREW_TEMPORAL_NAMESPACE": namespace,
        "GRIDCREW_S3_ENDPOINT": os.environ["GRIDCREW_TEST_S3_ENDPOINT"],
        "GRIDCREW_S3_BUCKET": "gridcrew-m2-s3-test",
        "GRIDCREW_S3_ACCESS_KEY": (
            os.environ["GRIDCREW_TEST_S3_ACCESS_KEY"] if role == "artifact" else "unused"
        ),
        "GRIDCREW_S3_SECRET_KEY": (
            os.environ["GRIDCREW_TEST_S3_SECRET_KEY"] if role == "artifact" else "unused"
        ),
        "GRIDCREW_OTEL_EXPORTER_OTLP_ENDPOINT": os.environ["GRIDCREW_TEST_OTLP_ENDPOINT"],
        "GRIDCREW_WORKER_HEALTH_PORT": str(port),
        "GRIDCREW_WORKER_HEALTH_PROBE_INTERVAL_SECONDS": "1",
    }


async def _start(role: str, namespace: str) -> OwnedProcess:
    port = _unused_loopback_port()
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        f"from gridcrew_worker_{role}.main import run; run()",
        cwd=ROOT,
        env=_environment(role, namespace, port),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    owned = OwnedProcess(role, process, port)
    owned.reader = asyncio.create_task(owned.read_output())
    return owned


async def _ready(owned: OwnedProcess) -> None:
    async with httpx.AsyncClient(timeout=2) as client:
        for _ in range(100):
            if owned.process.returncode is not None:
                pytest.fail(f"{owned.role} exited with {owned.process.returncode} before readiness")
            try:
                response = await client.get(f"http://127.0.0.1:{owned.port}/health/ready")
                if response.status_code == 200:
                    assert response.json() == {"status": "ok", "phase": "running"}
                    return
            except httpx.TransportError:
                pass
            await asyncio.sleep(0.2)
    pytest.fail(f"{owned.role} never observed its own native pollers")


async def _metrics(value: int) -> None:
    async with httpx.AsyncClient(timeout=3) as client:
        for _ in range(90):
            response = await client.get(os.environ["GRIDCREW_TEST_OTEL_METRICS_URL"])
            response.raise_for_status()
            samples = parse_gridcrew_metrics(response.text)
            observed = {
                sample.labels.get("worker_role")
                for sample in samples
                if sample.name == "gridcrew_worker_poll_ready" and sample.value == value
            }
            if set(ROLES) <= observed:
                health_samples = [
                    sample for sample in samples if sample.name.startswith("gridcrew_worker_poll_")
                ]
                assert all(
                    sample.labels.keys()
                    <= {"worker_role", "service_name", "deployment_environment_name"}
                    for sample in health_samples
                )
                assert all(sample.labels.get("worker_role") in ROLES for sample in health_samples)
                return
            await asyncio.sleep(0.5)
    pytest.fail("Real Collector did not receive all bounded Worker readiness observations")


@pytest.mark.integration
async def test_three_real_worker_entrypoints_poll_export_and_drain() -> None:
    for name in (
        "GRIDCREW_TEST_TEMPORAL_ADDRESS",
        "GRIDCREW_TEST_APP_DATABASE_URL",
        "GRIDCREW_TEST_S3_ENDPOINT",
        "GRIDCREW_TEST_S3_ACCESS_KEY",
        "GRIDCREW_TEST_S3_SECRET_KEY",
        "GRIDCREW_TEST_OTLP_ENDPOINT",
        "GRIDCREW_TEST_OTEL_METRICS_URL",
    ):
        if not os.environ.get(name):
            pytest.fail(f"Actual Worker health verification requires {name}; not skipped")
    namespace = "s6-worker-health-" + uuid4().hex
    admin = await Client.connect(os.environ["GRIDCREW_TEST_TEMPORAL_ADDRESS"])
    await admin.workflow_service.register_namespace(
        RegisterNamespaceRequest(
            namespace=namespace,
            workflow_execution_retention_period=Duration(seconds=86400),
        )
    )
    # Own fresh namespace: static production queues cannot consume retained
    # regression Tasks in default, and no DB/S3 state is reset or fabricated.
    client = await Client.connect(
        os.environ["GRIDCREW_TEST_TEMPORAL_ADDRESS"],
        namespace=namespace,
        identity="s6-read-only-observer-" + uuid4().hex,
        data_converter=DATA_CONVERTER,
    )
    processes: list[OwnedProcess] = []
    async with AsyncExitStack() as stack:
        for role in ROLES:
            owned = await _start(role, namespace)
            processes.append(owned)
            stack.push_async_callback(owned.stop)
        await asyncio.gather(*(_ready(owned) for owned in processes))
        # Other processes' real pollers do not make this non-polling client ready.
        assert not await probe_owned_pollers(
            client, [(AGENT_TASK_QUEUE, TaskQueueType.TASK_QUEUE_TYPE_WORKFLOW)]
        )
        request_id = str(uuid4())
        handle = await client.start_workflow(
            GridCrewPlatformSmokeWorkflow.run,
            SmokeWorkflowInput(
                request_id=request_id,
                correlation_id="s6-worker-health-" + request_id,
                trace_id=uuid4().hex,
                environment="test",
                fail_tool_attempts=1,
            ),
            id="s6-owned-health-smoke-" + request_id,
            task_queue=AGENT_TASK_QUEUE,
            execution_timeout=timedelta(seconds=90),
        )
        result = await asyncio.wait_for(handle.result(), 30)
        assert result.database_status == result.object_store_status == "ok"
        assert result.checksum_verified and result.tool_activity_attempt == 2
        await Replayer(
            workflows=[GridCrewPlatformSmokeWorkflow], data_converter=DATA_CONVERTER
        ).replay_workflow(await handle.fetch_history())
        await _metrics(1)
        await asyncio.gather(*(owned.stop() for owned in processes))
        assert all(owned.process.returncode == 0 for owned in processes)
        await _metrics(0)
        async with httpx.AsyncClient(timeout=3) as observer:
            response = await observer.get(os.environ["GRIDCREW_TEST_OTEL_METRICS_URL"])
            response.raise_for_status()
            operations = [
                sample
                for sample in parse_gridcrew_metrics(response.text)
                if sample.name.startswith("gridcrew_activity_")
                and sample.labels.get("operation") == "smoke.database"
            ]
            assert any(
                sample.name == "gridcrew_activity_retries_total" and sample.value >= 1
                for sample in operations
            )
            assert {
                sample.labels.get("outcome")
                for sample in operations
                if sample.name == "gridcrew_activity_attempts_total"
            } == {"failed", "completed"}
            assert all(
                sample.labels.keys()
                <= {"operation", "outcome", "service_name", "deployment_environment_name"}
                for sample in operations
            )
        secrets = (
            os.environ["GRIDCREW_TEST_S3_ACCESS_KEY"],
            os.environ["GRIDCREW_TEST_S3_SECRET_KEY"],
            urlsplit(os.environ["GRIDCREW_TEST_APP_DATABASE_URL"]).password,
        )
        for owned in processes:
            output = owned.output.decode()
            assert "Beginning worker shutdown" in output
            assert "Worker failed, shutting down" not in output
            assert all(secret not in output for secret in secrets if secret)
            async with httpx.AsyncClient(timeout=1) as browser:
                with pytest.raises(httpx.TransportError):
                    await browser.get(f"http://127.0.0.1:{owned.port}/health/ready")


@pytest.mark.integration
@pytest.mark.parametrize("role", ROLES)
async def test_actual_native_namespace_validation_failure_exits_nonzero(role: str) -> None:
    # The real server rejects this unregistered owned namespace during Worker
    # initialization. No production/default namespace is changed or stopped.
    namespace = "s6-unregistered-" + uuid4().hex
    observer = await Client.connect(os.environ["GRIDCREW_TEST_TEMPORAL_ADDRESS"])
    with pytest.raises(RPCError) as refused:
        await observer.workflow_service.describe_namespace(
            DescribeNamespaceRequest(namespace=namespace)
        )
    assert refused.value.status is RPCStatusCode.NOT_FOUND
    owned = await _start(role, namespace)
    try:
        await asyncio.wait_for(owned.process.wait(), 40)
        assert owned.process.returncode != 0
        assert owned.reader is not None
        await owned.reader
        assert b"RuntimeError" in owned.output
        # The actual server refusal was independently checked above. Product
        # startup now emits a safe typed failure rather than the raw traceback.
        assert b'"event":"unhandled_process_error"' in owned.output
    finally:
        await owned.stop()


@pytest.mark.integration
async def test_real_native_inflight_activity_drains_before_worker_shutdown_completes() -> None:
    address = os.environ.get("GRIDCREW_TEST_TEMPORAL_ADDRESS")
    if not address:
        pytest.fail("A locked actual Temporal Server is required; not skipped")
    # Only this UUID queue/workflow is used. No business Task/receipt/projection
    # or Schedule completion is produced by this infrastructure probe.
    client = await Client.connect(address)
    queue = "s6-owned-drain-" + uuid4().hex
    activities = OwnedDrainActivity()
    worker = Worker(
        client,
        task_queue=queue,
        workflows=[OwnedDrainWorkflow],
        activities=[activities.run],
        graceful_shutdown_timeout=timedelta(seconds=20),
    )
    health = WorkerHealth()
    server = WorkerHealthServer(health, 0)
    stop = asyncio.Event()

    async def probe() -> bool:
        return await probe_owned_pollers(
            client,
            [
                (queue, TaskQueueType.TASK_QUEUE_TYPE_WORKFLOW),
                (queue, TaskQueueType.TASK_QUEUE_TYPE_ACTIVITY),
            ],
        )

    managed = asyncio.create_task(
        run_owned_workers(
            [worker],
            stop=stop,
            health_server=server,
            probe=probe,
            probe_interval_seconds=0.1,
            install_signals=False,
        )
    )
    try:
        for _ in range(100):
            if health.ready:
                break
            if managed.done():
                await managed
            await asyncio.sleep(0.1)
        assert bool(health.ready)
        handle = await client.start_workflow(
            OwnedDrainWorkflow.run,
            id="s6-owned-drain-probe-" + uuid4().hex,
            task_queue=queue,
            execution_timeout=timedelta(seconds=45),
        )
        await asyncio.wait_for(activities.started.wait(), 10)
        stop.set()
        for _ in range(100):
            if health.phase == "draining":
                break
            await asyncio.sleep(0.01)
        assert health.phase == "draining" and not health.ready
        assert (
            not managed.done() and not bool(worker.is_shutdown) and not bool(activities.completed)
        )
        async with httpx.AsyncClient() as browser:
            response = await browser.get(f"http://127.0.0.1:{server.port}/health/ready")
            assert response.status_code == 503 and response.json()["phase"] == "draining"
        activities.release.set()
        await asyncio.wait_for(managed, 10)
        assert bool(worker.is_shutdown) and bool(activities.completed) and not worker.is_running
        # Shutdown drains the native Activity completion RPC. A parent WFT may
        # be completed during poll draining or remain open; Describe is the
        # evidence, not the Activity's return value alone.
        description = await handle.describe()
        if description.close_time is None:
            async with Worker(client, task_queue=queue, workflows=[OwnedDrainWorkflow]):
                assert (
                    await asyncio.wait_for(handle.result(), 10) == "owned-native-activity-drained"
                )
        else:
            assert await asyncio.wait_for(handle.result(), 10) == "owned-native-activity-drained"
        await Replayer(workflows=[OwnedDrainWorkflow]).replay_workflow(await handle.fetch_history())
    finally:
        activities.release.set()
        stop.set()
        await asyncio.wait_for(managed, 35)


@pytest.mark.integration
async def test_real_sdk_initialization_failure_drains_a_valid_sibling_worker() -> None:
    address = os.environ.get("GRIDCREW_TEST_TEMPORAL_ADDRESS")
    if not address:
        pytest.fail("A locked actual Temporal Server is required; not skipped")
    client = await Client.connect(address)
    rejected_client = await Client.connect(address, namespace="s6-unregistered-" + uuid4().hex)
    queue = "s6-owned-valid-peer-" + uuid4().hex
    good = Worker(
        client,
        task_queue=queue,
        workflows=[OwnedDrainWorkflow],
    )
    rejected = Worker(
        rejected_client,
        task_queue="s6-owned-invalid-peer-" + uuid4().hex,
        workflows=[OwnedDrainWorkflow],
    )

    class RejectedAfterStartedSibling:
        @property
        def is_running(self) -> bool:
            return rejected.is_running

        async def run(self) -> None:
            # The requirement is to drain an actually running native sibling,
            # not accidentally assert SDK shutdown on an unstarted validate.
            for _ in range(100):
                if good.is_running and await probe_owned_pollers(
                    client, [(queue, TaskQueueType.TASK_QUEUE_TYPE_WORKFLOW)]
                ):
                    break
                await asyncio.sleep(0.05)
            else:
                raise AssertionError("Valid native sibling never began owned polling")
            await rejected.run()

        async def shutdown(self) -> None:
            await rejected.shutdown()

    with pytest.raises(RuntimeError, match=r"[Nn]amespace"):
        await asyncio.wait_for(
            run_owned_workers([good, RejectedAfterStartedSibling()], install_signals=False), 10
        )
    assert good.is_shutdown and not good.is_running
