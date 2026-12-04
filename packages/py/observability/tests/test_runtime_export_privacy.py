"""Actual SDK runtime assembly and serialization, without an OTLP server."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_config import Environment, Settings
from gridcrew_observability.runtime import ObservabilityRuntime, configure_observability
from opentelemetry import metrics, trace
from opentelemetry.exporter.otlp.proto.common.metrics_encoder import encode_metrics
from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import ExportMetricsServiceRequest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import MetricExporter, MetricExportResult, MetricsData
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from pydantic import SecretStr

MARKER = "synthetic-runtime-private-metadata"


class _WireSpans(SpanExporter):
    def __init__(self) -> None:
        self.requests: list[bytes] = []
        self.stopped = False

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        self.requests.append(encode_spans(spans).SerializeToString())
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        self.stopped = True


class _WireMetrics(MetricExporter):
    def __init__(self) -> None:
        super().__init__()
        self.requests: list[bytes] = []
        self.stopped = False

    def export(
        self, metrics_data: MetricsData, timeout_millis: float = 10_000, **kwargs: Any
    ) -> MetricExportResult:
        self.requests.append(encode_metrics(metrics_data).SerializeToString())
        return MetricExportResult.SUCCESS

    def force_flush(self, timeout_millis: float = 10_000) -> bool:
        return True

    def shutdown(self, timeout_millis: float = 30_000, **kwargs: Any) -> None:
        self.stopped = True


def test_default_runtime_sanitizes_both_actual_sdk_export_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gridcrew_observability import runtime as module

    spans, measurements = _WireSpans(), _WireMetrics()
    monkeypatch.setenv("OTEL_RESOURCE_ATTRIBUTES", f"private.resource={MARKER}")
    monkeypatch.setenv("OTEL_SDK_DISABLED", "false")
    monkeypatch.setattr(module, "OTLPSpanExporter", lambda **kwargs: spans)
    monkeypatch.setattr(module, "OTLPMetricExporter", lambda **kwargs: measurements)
    # Use real providers/readers/processors, without mutating global SDK state.
    monkeypatch.setattr(trace, "set_tracer_provider", lambda provider: None)
    monkeypatch.setattr(metrics, "set_meter_provider", lambda provider: None)
    monkeypatch.setattr(module, "_configure_logging", lambda level: None)
    settings = Settings(
        env=Environment.TEST,
        service_name="gridcrew-api",
        database_url=SecretStr("postgresql+asyncpg://unused/unused"),
        s3_access_key=SecretStr("synthetic-unused"),
        s3_secret_key=SecretStr("synthetic-unused"),
    )
    runtime = configure_observability(settings)
    task_id = str(uuid4())
    original = RuntimeError(MARKER)
    try:
        # The real detector input remains in process-local SDK state. Only the
        # exported view may change, not the original recorded exception/span.
        assert runtime.trace_provider.resource.attributes["private.resource"] == MARKER
        with pytest.raises(RuntimeError) as raised:
            with runtime.tracer.start_as_current_span(
                "gridcrew.temporal.dispatch.start", attributes={"gridcrew.task_id": task_id}
            ):
                raise original
        assert raised.value is original and str(original) == MARKER
        runtime.request_counter.add(
            1,
            {
                "http.method": "GET",
                "http.route": "/api/v1/tasks",
                "http.response.status_code": 200,
                "result": "success",
            },
        )
        runtime.trace_provider.force_flush(timeout_millis=3000)
        runtime.meter_provider.force_flush(timeout_millis=3000)
        # These independently captured protobufs prove serialization of these
        # exports; flush booleans do not prove complete process/collector delivery.
        assert spans.requests and measurements.requests
        assert all(MARKER.encode() not in wire for wire in spans.requests + measurements.requests)
        trace_request = ExportTraceServiceRequest.FromString(spans.requests[0])
        resource_spans = trace_request.resource_spans[0]
        resource = {a.key: a.value.string_value for a in resource_spans.resource.attributes}
        assert resource["service.name"] == "gridcrew-api"
        assert resource["deployment.environment.name"] == "test"
        assert set(resource) == {
            "service.name",
            "deployment.environment.name",
            "service.instance.id",
        }
        scope = resource_spans.scope_spans[0]
        assert scope.scope.name == "gridcrew" and not scope.scope.version
        assert not scope.scope.attributes and not scope.schema_url and not resource_spans.schema_url
        assert scope.spans[0].attributes[0].value.string_value == task_id
        metric_request = ExportMetricsServiceRequest.FromString(measurements.requests[0])
        instruments = {
            metric.name: metric
            for resource_metrics in metric_request.resource_metrics
            for scope_metrics in resource_metrics.scope_metrics
            for metric in scope_metrics.metrics
        }
        assert instruments["gridcrew.service.starts"].sum.data_points[0].as_int == 1
        assert instruments["gridcrew.http.server.requests"].sum.data_points[0].as_int == 1
    finally:
        runtime.shutdown()
    assert spans.stopped and measurements.stopped


@pytest.mark.parametrize("failure", ["meter", "trace", "both"])
def test_metric_shutdown_error_does_not_prevent_trace_shutdown(failure: str) -> None:
    calls: list[str] = []
    meter_error, trace_error = RuntimeError("meter"), ValueError("trace")

    class Meter:
        def shutdown(self) -> None:
            calls.append("meter")
            if failure in {"meter", "both"}:
                raise meter_error

    class Traces:
        def shutdown(self) -> None:
            calls.append("trace")
            if failure in {"trace", "both"}:
                raise trace_error

    runtime = object.__new__(ObservabilityRuntime)
    runtime.meter_provider = cast(MeterProvider, Meter())
    runtime.trace_provider = cast(TracerProvider, Traces())
    with pytest.raises((RuntimeError, ValueError)) as raised:
        runtime.shutdown()
    assert calls == ["meter", "trace"]
    assert raised.value is (meter_error if failure == "meter" else trace_error)
    if failure == "both":
        assert trace_error.__context__ is meter_error
