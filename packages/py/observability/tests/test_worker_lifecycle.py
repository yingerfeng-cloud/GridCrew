"""Lifecycle unit doubles are not Temporal task completion evidence."""

from __future__ import annotations

import asyncio
from time import monotonic

import httpx
import pytest
from gridcrew_observability.worker_lifecycle import (
    WorkerHealth,
    WorkerHealthServer,
    run_owned_workers,
)
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import Gauge, InMemoryMetricReader


class OwnedWorkerDouble:
    def __init__(self, *, fail: bool = False) -> None:
        self.is_running = False
        self.started = asyncio.Event()
        self.stopped = asyncio.Event()
        self.draining = asyncio.Event()
        self.drained = False
        self.fail = fail

    async def run(self) -> None:
        self.is_running = True
        self.started.set()
        try:
            if self.fail:
                raise RuntimeError("unit Worker failed")
            await self.stopped.wait()
        finally:
            self.is_running = False
            self.drained = True

    async def shutdown(self) -> None:
        self.draining.set()
        self.stopped.set()


async def _wait_ready(health: WorkerHealth) -> None:
    for _ in range(200):
        if health.ready:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("No actual fresh successful health observation")


def test_worker_health_requires_fresh_success_and_never_fabricates_unknown_age() -> None:
    reader = InMemoryMetricReader()
    provider = MeterProvider(metric_readers=[reader])
    health = WorkerHealth(freshness_seconds=1)
    health.register_metrics(provider.get_meter("unit-test"), "tool")
    try:
        data = reader.get_metrics_data()
        assert data is not None
        metrics = data.resource_metrics[0].scope_metrics[0].metrics
        assert {metric.name for metric in metrics} == {"gridcrew.worker.poll.ready"}
        assert isinstance(metrics[0].data, Gauge)
        assert metrics[0].data.data_points[0].value == 0
        assert metrics[0].data.data_points[0].attributes == {"worker_role": "tool"}
        health.phase = "running"
        health.observe(True)
        assert bool(health.ready)
        health.observed_at = monotonic() - 2
        assert not bool(health.ready)
        health.observe(False)
        assert not bool(health.ready)
        health.observe(True)
        health.phase = "draining"
        assert not bool(health.ready)
        with pytest.raises(ValueError, match="bounded role"):
            health.register_metrics(provider.get_meter("unit-test"), "task-uuid")  # type: ignore[arg-type]
    finally:
        provider.shutdown()


async def test_loopback_health_is_bounded_and_exposes_no_request_values() -> None:
    health = WorkerHealth()
    server = WorkerHealthServer(health, 0)
    await server.start()
    try:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{server.port}") as client:
            assert (await client.get("/health/live")).status_code == 200
            assert (await client.get("/health/ready")).status_code == 503
            health.phase = "running"
            health.observe(True)
            response = await client.get("/health/ready", headers={"Authorization": "unit-secret"})
            assert response.status_code == 200
            assert response.json() == {"status": "ok", "phase": "running"}
            assert "unit-secret" not in response.text
            assert (await client.post("/health/ready")).status_code == 404
            assert (await client.get("/health/ready?tenant=unit-secret")).status_code == 404
            health.phase = "failed"
            assert (await client.get("/health/live")).status_code == 503
            assert (await client.get("/health/ready")).status_code == 503
        reader, writer = await asyncio.open_connection("127.0.0.1", server.port)
        writer.write(b"GET /health/ready HTTP/1.1\r\nX-Oversize: " + b"a" * 4096 + b"\r\n\r\n")
        await writer.drain()
        assert await asyncio.wait_for(reader.read(), 3) == b""
        writer.close()
        await writer.wait_closed()
    finally:
        await server.close()
    assert not server._connections


async def test_normal_stop_revokes_readiness_and_drains_all_owned_workers() -> None:
    workers = [OwnedWorkerDouble(), OwnedWorkerDouble()]
    health = WorkerHealth()
    stop = asyncio.Event()

    async def probe() -> bool:
        return True

    running = asyncio.create_task(
        run_owned_workers(
            workers,
            stop=stop,
            health_server=WorkerHealthServer(health, 0),
            probe=probe,
            probe_interval_seconds=0.02,
            install_signals=False,
        )
    )
    await _wait_ready(health)
    stop.set()
    await asyncio.wait_for(running, 2)
    assert health.phase == "stopped" and not health.ready
    assert all(worker.drained and worker.draining.is_set() for worker in workers)


@pytest.mark.parametrize("fail", [False, True])
async def test_unexpected_worker_exit_is_error_and_sibling_is_drained(fail: bool) -> None:
    exiting, sibling = OwnedWorkerDouble(fail=fail), OwnedWorkerDouble()
    if not fail:
        exiting.stopped.set()
    with pytest.raises(RuntimeError, match=r"unit Worker failed|before a managed drain"):
        await asyncio.wait_for(run_owned_workers([exiting, sibling], install_signals=False), 2)
    assert sibling.drained and not sibling.is_running


async def test_probe_exception_degrades_readiness_without_ending_workers() -> None:
    worker = OwnedWorkerDouble()
    health = WorkerHealth()
    stop = asyncio.Event()
    available = True

    async def probe() -> bool:
        if not available:
            raise ConnectionError("unit-secret dependency error must not be emitted")
        return True

    running = asyncio.create_task(
        run_owned_workers(
            [worker],
            stop=stop,
            health_server=WorkerHealthServer(health, 0),
            probe=probe,
            probe_interval_seconds=0.02,
            install_signals=False,
        )
    )
    await _wait_ready(health)
    available = False
    await asyncio.sleep(0.05)
    assert not health.ready and worker.is_running and not running.done()
    available = True
    await _wait_ready(health)
    stop.set()
    await running


async def test_health_bind_failure_starts_no_worker_and_leaves_no_monitor() -> None:
    listener = await asyncio.start_server(lambda _reader, _writer: None, "127.0.0.1", 0)
    assert listener.sockets is not None
    port = int(listener.sockets[0].getsockname()[1])
    worker = OwnedWorkerDouble()

    async def probe() -> bool:
        return True

    try:
        with pytest.raises(OSError):
            await run_owned_workers(
                [worker],
                health_server=WorkerHealthServer(WorkerHealth(), port),
                probe=probe,
                install_signals=False,
            )
        assert not worker.started.is_set()
    finally:
        listener.close()
        await listener.wait_closed()


async def test_failed_drain_is_bounded_and_does_not_report_success() -> None:
    class StalledDrainDouble(OwnedWorkerDouble):
        async def shutdown(self) -> None:
            self.draining.set()
            await asyncio.Event().wait()

    worker = StalledDrainDouble()
    stop = asyncio.Event()
    managed = asyncio.create_task(
        run_owned_workers(
            [worker],
            stop=stop,
            install_signals=False,
            shutdown_timeout_seconds=0.02,
        )
    )
    await worker.started.wait()
    stop.set()
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(managed, 1)
    assert worker.drained and not worker.is_running


async def test_manager_cancellation_drains_owned_workers_and_remains_cancellation() -> None:
    worker = OwnedWorkerDouble()
    managed = asyncio.create_task(run_owned_workers([worker], install_signals=False))
    await worker.started.wait()
    managed.cancel()
    with pytest.raises(asyncio.CancelledError):
        await managed
    assert worker.drained and worker.draining.is_set()


async def test_failed_sibling_never_waits_sdk_shutdown_of_uninitialized_worker() -> None:
    class PendingInitializationDouble(OwnedWorkerDouble):
        async def run(self) -> None:
            # Mirrors the locked SDK's validate-before-_started ordering.
            self.started.set()
            try:
                await asyncio.Event().wait()
            finally:
                self.drained = True

        async def shutdown(self) -> None:
            self.draining.set()
            # SDK's shutdown-complete event cannot be set before run starts.
            await asyncio.Event().wait()

    pending = PendingInitializationDouble()
    failed = OwnedWorkerDouble(fail=True)
    with pytest.raises(RuntimeError, match="unit Worker failed"):
        await asyncio.wait_for(
            run_owned_workers(
                [pending, failed], install_signals=False, shutdown_timeout_seconds=0.02
            ),
            1,
        )
    assert pending.started.is_set() and pending.drained and not pending.is_running
    assert not pending.draining.is_set(), "Never call an uninitialized SDK shutdown"


async def test_normal_stop_during_initialization_cancels_only_unstarted_run() -> None:
    class Initializing(OwnedWorkerDouble):
        async def run(self) -> None:
            self.started.set()
            try:
                await asyncio.Event().wait()
            finally:
                self.drained = True

    starting, running = Initializing(), OwnedWorkerDouble()
    stop = asyncio.Event()
    managed = asyncio.create_task(
        run_owned_workers([starting, running], stop=stop, install_signals=False)
    )
    await asyncio.gather(starting.started.wait(), running.started.wait())
    stop.set()
    await asyncio.wait_for(managed, 1)
    assert starting.drained and not starting.draining.is_set()
    assert running.drained and running.draining.is_set()
