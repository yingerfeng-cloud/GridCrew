"""Real local SDK threads/measurements with a memory exporter and owned sink.

No gRPC channel, receiver, external service, database, Key or model is created.
The observations prove the native reader lifecycle, not full measurement/privacy coverage.
"""

import copy
import json
import threading
from typing import Any
from uuid import uuid4

import pytest
from gridcrew_observability.privacy_otlp import (
    AuditedPeriodicExportingMetricReader,
    OtlpWindowLedger,
)
from opentelemetry.metrics import Observation
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import MetricExporter, MetricExportResult, MetricsData
from opentelemetry.sdk.resources import Resource


class MemoryExporter(MetricExporter):
    def __init__(self) -> None:
        super().__init__()
        self.exports: list[MetricsData] = []
        self.export_result = MetricExportResult.SUCCESS
        self.export_error: BaseException | None = None
        self.flush_result = True
        self.flush_error: BaseException | None = None
        self.shutdown_error: BaseException | None = None
        self.shutdown_calls: list[dict[str, Any]] = []
        self.entered = threading.Event()
        self.release: threading.Event | None = None

    def export(
        self, metrics_data: MetricsData, timeout_millis: float = 10_000, **kwargs: Any
    ) -> MetricExportResult:
        self.exports.append(metrics_data)
        self.entered.set()
        if self.release is not None:
            assert self.release.wait(5), "owned software exporter release timed out"
        if self.export_error is not None:
            raise self.export_error
        return self.export_result

    def force_flush(self, timeout_millis: float = 10_000) -> bool:
        if self.flush_error is not None:
            raise self.flush_error
        return self.flush_result

    def shutdown(self, timeout_millis: float = 30_000, **kwargs: Any) -> None:
        self.shutdown_calls.append({"timeout_millis": timeout_millis, **kwargs})
        if self.shutdown_error is not None:
            raise self.shutdown_error


def prepared(
    monkeypatch: pytest.MonkeyPatch, *, interval: float = 60_000
) -> tuple[Any, Any, Any, Any, list[Any]]:
    monkeypatch.setenv("OTEL_SDK_DISABLED", "false")
    events: list[Any] = []
    ledger = OtlpWindowLedger(
        str(uuid4()),
        str(uuid4()),
        lambda kind, row, raw: events.append((kind, copy.deepcopy(row), raw)),
        enabled=True,
    )
    ledger.open_window(str(uuid4()), "a" * 64, "b" * 64)
    exporter = MemoryExporter()
    reader = AuditedPeriodicExportingMetricReader(
        exporter,
        ledger,
        enabled=True,
        export_interval_millis=interval,
    )
    provider = MeterProvider(
        metric_readers=[reader],
        resource=Resource.create({"service.name": "gridcrew-worker-agent"}),
        shutdown_on_exit=False,
    )
    counter = provider.get_meter("gridcrew").create_counter("software.reader.count")
    counter.add(2)
    return exporter, reader, provider, ledger, events


def test_disabled_reader_does_not_start_native_thread_or_touch_exporter() -> None:
    with pytest.raises(ValueError, match="disabled"):
        AuditedPeriodicExportingMetricReader(None, None)  # type: ignore[arg-type]


def test_real_sdk_collection_export_flush_shutdown_and_thread_exit_are_originals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exporter, reader, provider, ledger, events = prepared(monkeypatch)
    try:
        assert reader.force_flush(timeout_millis=5000) is True
    finally:
        provider.shutdown(timeout_millis=5000)
    closing = reader.native_closing()
    assert closing["unavailable_codes"] == []
    assert closing["collect_bound"] and closing["shutdown_returned"]
    assert all(value == 0 for value in closing["inflight"].values())
    assert closing["counts"]["collect"] >= 2 and closing["counts"]["export"] >= 2
    assert closing["last_results"]["force_flush"]["result_bool"] is True
    assert closing["last_results"]["exporter_force_flush"]["result_bool"] is True
    assert closing["last_results"]["export"]["result_name"] == "SUCCESS"
    thread = closing["periodic_thread"]
    assert thread["created"] and thread["started"] and thread["ended"]
    assert thread["alive"] is False and type(thread["ident"]) is int
    assert closing["aggregation_drop_count"] is None
    assert closing["scope_completeness_claimed"] is False
    assert closing["publisher_instance"] == ledger.publisher_instance
    assert closing["receiver_instance"] == ledger.receiver_instance
    assert closing["window_id"] == ledger.window["window_id"]
    assert exporter.exports and exporter.shutdown_calls
    assert "timeout" in exporter.shutdown_calls[0]  # Exact locked SDK keyword is preserved.
    native = [(kind, row, raw) for kind, row, raw in events if kind.startswith("metric_reader_")]
    assert [row["native_sequence"] for _, row, _ in native] == list(range(1, len(native) + 1))
    assert all(json.loads(raw) == row for _, row, raw in native)
    pairs: dict[tuple[str, int], list[str]] = {
        (row["operation"], row["call_id"]): []
        for kind, row, _ in native
        if kind == "metric_reader_native" and "call_id" in row
    }
    for kind, row, _ in native:
        if kind == "metric_reader_native" and "call_id" in row:
            pairs[row["operation"], row["call_id"]].append(row["phase"])
    assert all(phases == ["start", "end"] for phases in pairs.values())


@pytest.mark.parametrize("problem", ["export_result", "export_exception", "exporter_flush"])
def test_sdk_true_does_not_hide_actual_exporter_failure(
    monkeypatch: pytest.MonkeyPatch,
    problem: str,
) -> None:
    exporter, reader, provider, _, events = prepared(monkeypatch)
    if problem == "export_result":
        exporter.export_result = MetricExportResult.FAILURE
        code = "metric_native_export_not_successful"
    elif problem == "export_exception":
        exporter.export_error = RuntimeError("private-error-content-never-native-record")
        code = "metric_native_export_failed"
    else:
        exporter.flush_result = False
        code = "metric_native_exporter_flush_not_successful"
    try:
        # This is the real locked SDK behavior, not the audit observer's verdict.
        assert reader.force_flush(timeout_millis=5000) is True
    finally:
        provider.shutdown(timeout_millis=5000)
    closing = reader.native_closing()
    assert code in closing["unavailable_codes"]
    assert "private-error-content-never-native-record" not in repr(events)


def test_actual_flush_exception_is_preserved_and_monotonically_recorded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exporter, reader, provider, _, _ = prepared(monkeypatch)
    failure = RuntimeError("original exporter flush failed")
    exporter.flush_error = failure
    try:
        with pytest.raises(RuntimeError) as caught:
            reader.force_flush(timeout_millis=5000)
        assert caught.value is failure
    finally:
        provider.shutdown(timeout_millis=5000)
    closing = reader.native_closing()
    assert closing["operation_errors"]["force_flush"] == "RuntimeError"
    assert closing["operation_errors"]["exporter_force_flush"] == "RuntimeError"


def test_actual_shutdown_exception_is_not_replaced_by_an_idempotent_sdk_return(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exporter, reader, provider, _, events = prepared(monkeypatch)
    failure = RuntimeError("private-shutdown-error-never-native-record")
    exporter.shutdown_error = failure
    try:
        with pytest.raises(RuntimeError) as caught:
            reader.shutdown(timeout_millis=5000)
        assert caught.value is failure
    finally:
        exporter.shutdown_error = None
        provider.shutdown(timeout_millis=5000)
    closing = reader.native_closing()
    assert closing["operation_errors"]["shutdown"] == "RuntimeError"
    assert closing["operation_errors"]["exporter_shutdown"] == "RuntimeError"
    assert "metric_native_shutdown_failed" in closing["unavailable_codes"]
    assert "private-shutdown-error-never-native-record" not in repr(events)


def test_unbound_reader_shutdown_cannot_invent_collection_callback_coverage() -> None:
    ledger = OtlpWindowLedger(str(uuid4()), str(uuid4()), lambda *args: None, enabled=True)
    reader = AuditedPeriodicExportingMetricReader(
        MemoryExporter(),
        ledger,
        enabled=True,
        export_interval_millis=60_000,
    )
    reader.shutdown(timeout_millis=5000)
    closing = reader.native_closing()
    assert not closing["collect_bound"]
    assert "metric_native_collect_binding_unavailable" in closing["unavailable_codes"]


def test_real_periodic_thread_timeout_and_inflight_exports_cannot_be_called_drained(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exporter, reader, provider, _, _ = prepared(monkeypatch, interval=10)
    release = threading.Event()
    exporter.release = release
    try:
        assert exporter.entered.wait(5)
        reader.shutdown(timeout_millis=1)
        closing = reader.native_closing()
        assert closing["periodic_thread"]["alive"] is True
        assert closing["inflight"]["export"] == closing["inflight"]["receive"] == 1
        assert "metric_native_periodic_thread_alive" in closing["unavailable_codes"]
        assert "metric_native_operations_inflight" in closing["unavailable_codes"]
    finally:
        release.set()
        reader._daemon_thread.join(timeout=5)
        provider.shutdown(timeout_millis=5000)
    final = reader.native_closing()
    assert final["periodic_thread"]["alive"] is False
    assert "metric_native_periodic_thread_alive" in final["unavailable_codes"]


def test_actual_sdk_observable_callback_before_export_is_inflight_until_it_finishes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, reader, provider, _, _ = prepared(monkeypatch, interval=10)
    entered, release = threading.Event(), threading.Event()

    def observe(options: Any) -> list[Observation]:
        entered.set()
        assert release.wait(5), "owned observable callback release timed out"
        return [Observation(1)]

    provider.get_meter("gridcrew").create_observable_counter(
        "software.reader.observable", callbacks=[observe]
    )
    try:
        assert entered.wait(5)
        reader.shutdown(timeout_millis=1)
        closing = reader.native_closing()
        assert closing["inflight"]["collect"] == 1
        assert closing["inflight"]["receive"] == closing["inflight"]["export"] == 0
        assert "metric_native_operations_inflight" in closing["unavailable_codes"]
    finally:
        release.set()
        reader._daemon_thread.join(timeout=5)
        provider.shutdown(timeout_millis=5000)
    assert not reader.native_closing()["periodic_thread"]["alive"]


def test_sink_failure_is_gap_and_does_not_change_sdk_export_or_shutdown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exporter, reader, provider, ledger, _ = prepared(monkeypatch)

    def broken(*args: Any) -> None:
        raise OSError("synthetic private sink failed")

    ledger.sink = broken
    try:
        assert reader.force_flush(timeout_millis=5000) is True
    finally:
        provider.shutdown(timeout_millis=5000)
    closing = reader.native_closing()
    assert exporter.exports and exporter.shutdown_calls
    assert "metric_native_audit_sink_failed" in closing["unavailable_codes"]


def test_actual_final_collect_after_shutdown_is_late_native_activity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, reader, provider, _, _ = prepared(monkeypatch)
    provider.shutdown(timeout_millis=5000)
    reader.collect(timeout_millis=5000)
    assert "metric_native_operation_after_shutdown" in reader.native_closing()["unavailable_codes"]
