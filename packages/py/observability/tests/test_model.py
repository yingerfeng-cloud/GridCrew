"""Physical observation semantics with actual in-memory OpenTelemetry; no provider traffic."""

from collections.abc import Iterator
from decimal import Decimal
from uuid import uuid4

import pytest
from gridcrew_observability.model import (
    EXCHANGE_OUTCOMES,
    MODEL_PROVIDERS,
    ExchangeOutcome,
    ModelProvider,
    ModelTelemetry,
)
from gridcrew_observability.privacy import PrivacySpanExporter
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader, NumberDataPoint
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode, Tracer


@pytest.fixture
def telemetry() -> Iterator[
    tuple[ModelTelemetry, InMemorySpanExporter, InMemoryMetricReader, Tracer]
]:
    exporter = InMemorySpanExporter()
    traces = TracerProvider()
    traces.add_span_processor(SimpleSpanProcessor(PrivacySpanExporter(exporter)))
    reader = InMemoryMetricReader()
    meters = MeterProvider(metric_readers=[reader])
    tracer = traces.get_tracer("test")
    try:
        yield ModelTelemetry(tracer, meters.get_meter("test")), exporter, reader, tracer
    finally:
        traces.shutdown()
        meters.shutdown()


@pytest.mark.parametrize("provider", sorted(MODEL_PROVIDERS))
@pytest.mark.parametrize("outcome", sorted(EXCHANGE_OUTCOMES))
def test_finite_exchange_outcomes_and_missing_usage_are_not_zero(
    telemetry: tuple[ModelTelemetry, InMemorySpanExporter, InMemoryMetricReader, Tracer],
    provider: ModelProvider,
    outcome: ExchangeOutcome,
) -> None:
    model, exporter, reader, tracer = telemetry
    call = str(uuid4())
    marker = "model-synthetic-private-marker"
    with tracer.start_as_current_span("gridcrew.activity.agent.cognition") as parent:
        with model.observe(provider, {"gridcrew.call_id": call, "body": marker}, 2) as observed:
            observed.result(outcome, {}, cost_status="unknown", currency=None, amount=None)
    span = exporter.get_finished_spans()[0]
    assert span.name == "gridcrew.model.exchange"
    assert span.parent is not None and span.parent.span_id == parent.get_span_context().span_id
    assert span.attributes == {
        "gridcrew.call_id": call,
        "gridcrew.model.provider": provider,
        "gridcrew.model.attempt": 2,
        "gridcrew.model.outcome": outcome,
    }
    assert (span.status.status_code is StatusCode.ERROR) is (outcome != "received")
    assert not span.events and span.status.description is None and marker not in span.to_json()
    data = reader.get_metrics_data()
    assert data is not None
    points = {
        metric.name: tuple(metric.data.data_points)
        for resource in data.resource_metrics
        for scope in resource.scope_metrics
        for metric in scope.metrics
    }
    assert set(points) == {
        "gridcrew.model.exchange.attempts",
        "gridcrew.model.exchange.duration",
        "gridcrew.model.usage.unknown",
        "gridcrew.model.cost.unknown",
    }
    attempts = points["gridcrew.model.exchange.attempts"]
    assert len(attempts) == 1 and isinstance(attempts[0], NumberDataPoint)
    assert attempts[0].value == 1
    assert attempts[0].attributes == {"provider": provider, "outcome": outcome}
    unknown = points["gridcrew.model.usage.unknown"]
    assert len(unknown) == 4
    missing_kinds = set()
    for point in unknown:
        assert isinstance(point, NumberDataPoint) and point.value == 1 and point.attributes
        missing_kinds.add(point.attributes["token_kind"])
    assert missing_kinds == {
        "input",
        "output",
        "cached_input",
        "reasoning_output",
    }


@pytest.mark.parametrize("cost_status", ["actual", "estimated"])
def test_reported_zero_and_amount_samples_preserve_their_knowledge_kind(
    telemetry: tuple[ModelTelemetry, InMemorySpanExporter, InMemoryMetricReader, Tracer],
    cost_status: str,
) -> None:
    from typing import Literal, cast

    from opentelemetry.sdk.metrics.export import HistogramDataPoint

    model, _, reader, _ = telemetry
    with model.observe("bailian", {}, 1) as observed:
        observed.result(
            "received",
            {"input": 0, "output": 12, "cached_input": 0, "reasoning_output": None},
            cost_status=cast(Literal["actual", "estimated"], cost_status),
            currency="CNY",
            amount=Decimal("0.00123456"),
        )
    data = reader.get_metrics_data()
    assert data is not None
    points = {
        metric.name: tuple(metric.data.data_points)
        for resource in data.resource_metrics
        for scope in resource.scope_metrics
        for metric in scope.metrics
    }
    tokens = points["gridcrew.model.reported.tokens"]
    assert len(tokens) == 3
    actual = {}
    for point in tokens:
        assert isinstance(point, HistogramDataPoint) and point.attributes and point.count == 1
        actual[point.attributes["token_kind"]] = point.sum
    assert actual == {"input": 0, "output": 12, "cached_input": 0}
    missing = points["gridcrew.model.usage.unknown"]
    assert len(missing) == 1 and isinstance(missing[0], NumberDataPoint)
    assert missing[0].attributes == {
        "provider": "bailian",
        "token_kind": "reasoning_output",
    }
    cost = points["gridcrew.model.reported.cost"]
    assert len(cost) == 1 and isinstance(cost[0], HistogramDataPoint)
    assert cost[0].count == 1 and cost[0].sum == pytest.approx(0.00123456)
    assert cost[0].attributes == {
        "provider": "bailian",
        "cost_status": cost_status,
        "currency": "CNY",
    }
    assert "gridcrew.model.cost.unknown" not in points
