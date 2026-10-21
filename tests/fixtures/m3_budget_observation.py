"""Real OTel readers/exporter; no global providers, network exporters or model requests."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from gridcrew_observability.model_budget import ModelBudgetTelemetry
from gridcrew_observability.privacy import PrivacySpanExporter
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader, NumberDataPoint
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter


@dataclass
class BudgetTelemetryProbe:
    observation: ModelBudgetTelemetry
    exporter: InMemorySpanExporter
    reader: InMemoryMetricReader
    traces: TracerProvider

    def points(self) -> dict[str, list[NumberDataPoint]]:
        data = self.reader.get_metrics_data()
        if data is None:
            return {}
        return {
            metric.name: [
                point for point in metric.data.data_points if isinstance(point, NumberDataPoint)
            ]
            for resource in data.resource_metrics
            for scope in resource.scope_metrics
            for metric in scope.metrics
        }

    def total(self, name: str) -> float:
        return sum(float(point.value) for point in self.points().get(name, []))


@contextmanager
def budget_telemetry() -> Iterator[BudgetTelemetryProbe]:
    exporter = InMemorySpanExporter()
    traces = TracerProvider()
    traces.add_span_processor(SimpleSpanProcessor(PrivacySpanExporter(exporter)))
    reader = InMemoryMetricReader()
    meters = MeterProvider(metric_readers=[reader])
    try:
        yield BudgetTelemetryProbe(
            ModelBudgetTelemetry(traces.get_tracer("gridcrew"), meters.get_meter("gridcrew")),
            exporter,
            reader,
            traces,
        )
    finally:
        traces.shutdown()
        meters.shutdown()
