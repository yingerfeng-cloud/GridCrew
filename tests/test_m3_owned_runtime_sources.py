"""Owned startup order and actual OTel SDK drain, with explicit memory exports.

No original service, network, model, credentials or PostgreSQL is used.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from gridcrew_observability import owned_runtime_binding as owned
from gridcrew_observability import runtime as runtime_module
from gridcrew_observability.export_binding import LocalOtlpBinding, bind_local_otlp
from gridcrew_observability.privacy_otlp import OtlpWindowLedger
from gridcrew_observability.worker_lifecycle import run_owned_workers
from opentelemetry import metrics, trace
from opentelemetry.sdk.metrics.export import MetricExporter, MetricExportResult, MetricsData
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult


class Worker:
    def __init__(self) -> None:
        self.is_running = False
        self.started, self.stopped = asyncio.Event(), asyncio.Event()
        self.drained = False

    async def run(self) -> None:
        self.is_running = True
        self.started.set()
        try:
            await self.stopped.wait()
        finally:
            self.is_running, self.drained = False, True

    async def shutdown(self) -> None:
        self.stopped.set()


async def test_source_opening_precedes_actual_managed_poll_tasks_and_preserves_drain() -> None:
    entered, release, stop = asyncio.Event(), asyncio.Event(), asyncio.Event()
    worker = Worker()

    async def opening() -> None:
        entered.set()
        await release.wait()

    with owned.install_owned_worker_opening(opening):
        running = asyncio.create_task(run_owned_workers([worker], stop=stop, install_signals=False))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            assert not worker.started.is_set() and not worker.is_running
            release.set()
            await asyncio.wait_for(worker.started.wait(), 2)
        finally:
            release.set()
            stop.set()
            await asyncio.wait_for(running, 2)
    assert worker.drained and not worker.is_running


async def test_source_opening_failure_never_starts_a_poller_and_context_resets() -> None:
    worker = Worker()

    async def fail() -> None:
        raise RuntimeError("source opening rejected")

    await owned.open_owned_worker_sources()  # Normal non-owned startup remains unchanged.
    with owned.install_owned_worker_opening(fail):
        with pytest.raises(ValueError, match="One original"):
            with owned.install_owned_worker_opening(fail):
                pass
        with pytest.raises(RuntimeError, match="source opening rejected"):
            await run_owned_workers([worker], install_signals=False)
    await owned.open_owned_worker_sources()
    assert not worker.started.is_set()


def test_real_sdk_owned_runtime_drains_reader_without_changing_default_providers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows: list[Any] = []
    exports: list[str] = []

    class MemorySpans(SpanExporter):
        def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
            exports.append("spans")
            return SpanExportResult.SUCCESS

        def force_flush(self, timeout_millis: int = 30000) -> bool:
            return True

        def shutdown(self) -> None:
            exports.append("span_shutdown")

    class MemoryMetrics(MetricExporter):
        def export(
            self, metrics_data: MetricsData, timeout_millis: float = 10000, **kwargs: Any
        ) -> MetricExportResult:
            exports.append("metrics")
            return MetricExportResult.SUCCESS

        def force_flush(self, timeout_millis: float = 10000) -> bool:
            return True

        def shutdown(self, timeout_millis: float = 30000, **kwargs: Any) -> None:
            exports.append("metric_shutdown")

    monkeypatch.setattr(owned, "AuditedOTLPSpanExporter", lambda *a, **kw: MemorySpans())
    monkeypatch.setattr(owned, "AuditedOTLPMetricExporter", lambda *a, **kw: MemoryMetrics())
    monkeypatch.setattr(runtime_module, "_configure_logging", lambda level: None)
    monkeypatch.setattr(trace, "set_tracer_provider", lambda provider: None)
    monkeypatch.setattr(metrics, "set_meter_provider", lambda provider: None)
    ledger = OtlpWindowLedger(
        str(uuid4()), str(uuid4()), lambda *row: rows.append(row), enabled=True
    )
    ledger.open_window(str(uuid4()), "a" * 64, "b" * 64)
    assert owned.owned_telemetry_providers(Resource({})) is None
    configuration = owned.OwnedTelemetryConfiguration(ledger)
    with (
        bind_local_otlp(LocalOtlpBinding("http://127.0.0.1:9", "c" * 64)),
        owned.install_owned_telemetry(configuration),
    ):
        settings: Any = SimpleNamespace(
            log_level="INFO",
            service_name="gridcrew-worker-tool",
            env=SimpleNamespace(value="development"),
        )
        runtime = runtime_module.configure_observability(settings)
        with pytest.raises(ValueError, match="One original"):
            owned.owned_telemetry_providers(Resource({}))
        with runtime.trace_provider.get_tracer("gridcrew").start_as_current_span("observation"):
            pass
        runtime.meter_provider.get_meter("gridcrew").create_counter("gridcrew.service.starts").add(
            1, {"gridcrew.service.name": "gridcrew-worker-tool"}
        )
        runtime.meter_provider.shutdown(timeout_millis=5000)
        runtime.trace_provider.shutdown()
    final = [meta for kind, meta, _ in rows if kind == "metric_reader_closing"][-1]
    assert final["shutdown_returned"] is True and final["counts"]["force_flush"] >= 1
    assert final["periodic_thread"]["alive"] is False
    assert all(value == 0 for value in final["inflight"].values())
    assert {"metric_shutdown", "span_shutdown"} <= set(exports)
    assert owned.owned_telemetry_providers(Resource({})) is None
