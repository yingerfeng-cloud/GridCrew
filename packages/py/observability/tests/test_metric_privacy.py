"""Actual SDK/OTLP boundary checks; these are not complete process-window evidence."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from gridcrew_observability.metric_privacy import (
    HTTP_ROUTES,
    INSTRUMENTS,
    PrivacyMetricExporter,
    safe_metrics_data,
)
from opentelemetry.exporter.otlp.proto.common._internal.metrics_encoder import encode_metrics
from opentelemetry.sdk.metrics import Counter, MeterProvider
from opentelemetry.sdk.metrics._internal.exemplar import Exemplar
from opentelemetry.sdk.metrics.export import (
    AggregationTemporality,
    Buckets,
    DataT,
    ExponentialHistogram,
    ExponentialHistogramDataPoint,
    Gauge,
    Histogram,
    HistogramDataPoint,
    InMemoryMetricReader,
    Metric,
    MetricExporter,
    MetricExportResult,
    MetricsData,
    NumberDataPoint,
    ResourceMetrics,
    ScopeMetrics,
    Sum,
)
from opentelemetry.sdk.metrics.view import SumAggregation
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.util.instrumentation import InstrumentationScope

MARKER = "metric-private-canary-do-not-export"
RESOURCE = Resource(
    {"service.name": "gridcrew-worker-agent", "deployment.environment.name": "test"}
)
SCOPE = InstrumentationScope("gridcrew")


def _data(*metrics: Metric) -> MetricsData:
    return MetricsData((ResourceMetrics(RESOURCE, (ScopeMetrics(SCOPE, metrics, ""),), ""),))


def _number(attributes: dict[str, Any] | None = None, value: int | float = 13) -> NumberDataPoint:
    return NumberDataPoint(
        attributes if attributes is not None else {"provider": "bailian"}, 5, 10, value, ()
    )


def _counter(*points: NumberDataPoint, name: str = "gridcrew.model.cost.unknown") -> Metric:
    return Metric(
        name, MARKER, "{exchange}", Sum(points or (_number(),), AggregationTemporality.DELTA, True)
    )


def _metrics(data: MetricsData) -> tuple[Metric, ...]:
    return tuple(
        metric
        for resource in data.resource_metrics
        for scope in resource.scope_metrics
        for metric in scope.metrics
    )


def test_locked_otlp_encoder_sees_only_projected_metadata_and_exemplar_labels() -> None:
    exemplar = Exemplar({"provider": "ark", "body": MARKER, "currency": MARKER}, 7, 8, 9, 10)
    point = replace(_number(), exemplars=(exemplar,))
    scope = InstrumentationScope(
        MARKER, version=MARKER, schema_url=MARKER, attributes={"body": MARKER}
    )
    resource = Resource({"service.name": MARKER, "body": MARKER}, schema_url=MARKER)
    original = MetricsData(
        (ResourceMetrics(resource, (ScopeMetrics(scope, (_counter(point),), MARKER),), MARKER),)
    )
    safe = safe_metrics_data(original)
    encoded = encode_metrics(safe)
    assert MARKER.encode() not in encoded.SerializeToString()
    assert MARKER in original.to_json()
    metric = _metrics(safe)[0]
    assert metric.unit == "{exchange}" and metric.description == ""
    assert metric.data.data_points[0] == replace(
        point, exemplars=(replace(exemplar, filtered_attributes={"provider": "ark"}),)
    )
    assert (
        encoded.resource_metrics[0].resource.attributes[0].value.string_value
        == "gridcrew-unclassified-service"
    )
    assert encoded.resource_metrics[0].scope_metrics[0].scope.name == "observation"
    assert (
        safe.resource_metrics[0].schema_url
        == safe.resource_metrics[0].scope_metrics[0].schema_url
        == ""
    )


@pytest.mark.parametrize(
    "attributes",
    [
        {"provider": MARKER},
        {"provider": "bailian", "body": MARKER},
        {},
        {"provider": ["bailian"]},
        {"provider": True},
        {"provider": 1},
    ],
)
def test_invalid_point_is_absent_without_relabelling_other_series(
    attributes: dict[str, Any],
) -> None:
    valid = _number(value=17)
    original = _data(_counter(valid, _number(attributes, 999)))
    safe = safe_metrics_data(original)
    assert _metrics(safe)[0].data.data_points == (valid,)
    encoded = encode_metrics(safe)
    assert len(encoded.resource_metrics[0].scope_metrics[0].metrics[0].sum.data_points) == 1
    assert encoded.resource_metrics[0].scope_metrics[0].metrics[0].sum.data_points[0].as_int == 17


def test_unknown_instrument_and_all_invalid_points_are_absent_not_zero() -> None:
    data = _data(
        _counter(name="gridcrew.private." + MARKER), _counter(_number({"provider": MARKER}))
    )
    safe = safe_metrics_data(data)
    assert not safe.resource_metrics
    assert not encode_metrics(safe).resource_metrics


@pytest.mark.parametrize("unit", [MARKER, "USD", "s", ""])
def test_wrong_original_unit_is_rejected_never_relabelled(unit: str) -> None:
    original = replace(_counter(), unit=unit)
    raw = encode_metrics(_data(original))
    assert raw.resource_metrics[0].scope_metrics[0].metrics[0].unit == unit
    assert not encode_metrics(safe_metrics_data(_data(original))).resource_metrics


@pytest.mark.parametrize(
    "kind", ["gauge_as_counter", "updown_as_counter", "counter_as_gauge", "counter_as_histogram"]
)
def test_wrong_original_measurement_kind_is_rejected(kind: str) -> None:
    if kind == "gauge_as_counter":
        original = replace(_counter(), data=Gauge((_number(),)))
    elif kind == "updown_as_counter":
        original = replace(_counter(), data=Sum((_number(),), AggregationTemporality.DELTA, False))
    elif kind == "counter_as_gauge":
        original = replace(
            _counter(_number({"worker_role": "agent"})), name="gridcrew.worker.poll.ready", unit=""
        )
    else:
        original = replace(
            _counter(_number({"provider": "ark", "token_kind": "input"})),
            name="gridcrew.model.reported.tokens",
            unit="{token}",
        )
    assert not safe_metrics_data(_data(original)).resource_metrics


def test_empty_unit_accepts_only_sdk_empty_spellings() -> None:
    metric = Metric(
        "gridcrew.worker.poll.ready", "", None, Gauge((_number({"worker_role": "agent"}),))
    )
    assert _metrics(safe_metrics_data(_data(metric)))[0].unit == ""


def test_valid_distinct_process_instances_remain_separate_after_projection() -> None:
    one = _data(_counter()).resource_metrics[0]
    instances = ("00000000-0000-4000-8000-000000000001", "00000000-0000-4000-8000-000000000002")
    original = MetricsData(
        tuple(
            replace(
                one,
                resource=Resource(
                    {**RESOURCE.attributes, "service.instance.id": instance, "body": MARKER}
                ),
            )
            for instance in instances
        )
    )
    safe = safe_metrics_data(original)
    assert len(safe.resource_metrics) == 2
    assert len(encode_metrics(safe).resource_metrics) == 2
    assert {
        resource.resource.attributes["service.instance.id"] for resource in safe.resource_metrics
    } == set(instances)


@pytest.mark.parametrize("name", sorted(INSTRUMENTS))
def test_each_registered_instrument_preserves_all_finite_label_values(name: str) -> None:
    spec = INSTRUMENTS[name]
    labels = {key: next(iter(values)) for key, values in spec.labels.items()}
    points = [_number(labels)]
    for key, values in spec.labels.items():
        points.extend(_number({**labels, key: value}) for value in values)
    data: DataT
    if spec.kind == "histogram":
        data = Histogram(
            tuple(
                HistogramDataPoint(point.attributes, 5, 10, 1, 13, (1,), (), 13, 13, ())
                for point in points
            ),
            AggregationTemporality.CUMULATIVE,
        )
    elif spec.kind == "gauge":
        data = Gauge(tuple(points))
    else:
        data = Sum(tuple(points), AggregationTemporality.DELTA, spec.kind == "counter")
    original = Metric(name, MARKER, spec.unit, data)
    safe = _metrics(safe_metrics_data(_data(original)))[0]
    assert safe.data == original.data
    assert safe.unit == spec.unit and safe.description == spec.description
    assert MARKER.encode() not in encode_metrics(_data(safe)).SerializeToString()


def test_all_numeric_shapes_keep_measurements_buckets_exemplars_and_temporality() -> None:
    exemplar = Exemplar({"body": MARKER}, 3.5, 11, 12, 13)
    number = replace(_number({"status": "pending"}, -3), exemplars=(exemplar,))
    histogram = HistogramDataPoint(
        {"operation": "task.prepare", "outcome": "completed"},
        5,
        10,
        3,
        7.5,
        (1, 1, 1),
        (2.0, 4.0),
        1.0,
        4.5,
        (exemplar,),
    )
    exponential = ExponentialHistogramDataPoint(
        {"provider": "ark", "token_kind": "input"},
        5,
        10,
        3,
        7.5,
        2,
        1,
        Buckets(-1, (1, 1)),
        Buckets(0, ()),
        0,
        1,
        4.5,
        (exemplar,),
    )
    metrics = (
        Metric(
            "gridcrew.events.backlog",
            "",
            "{event}",
            Sum((number,), AggregationTemporality.DELTA, False),
        ),
        Metric(
            "gridcrew.activity.duration",
            "",
            "s",
            Histogram((histogram,), AggregationTemporality.CUMULATIVE),
        ),
        Metric(
            "gridcrew.model.reported.tokens",
            "",
            "{token}",
            ExponentialHistogram((exponential,), AggregationTemporality.DELTA),
        ),
        Metric(
            "gridcrew.worker.poll.ready", "", "", Gauge((_number({"worker_role": "agent"}, 1),))
        ),
    )
    safe = _metrics(safe_metrics_data(_data(*metrics)))
    for before, after in zip(metrics, safe, strict=True):
        expected_points = tuple(
            replace(
                point,
                exemplars=tuple(replace(item, filtered_attributes={}) for item in point.exemplars),
            )
            for point in before.data.data_points
        )
        assert after.data.data_points == expected_points
        assert type(after.data) is type(before.data)
        if isinstance(before.data, (Sum, Histogram, ExponentialHistogram)):
            assert isinstance(after.data, (Sum, Histogram, ExponentialHistogram))
            assert after.data.aggregation_temporality == before.data.aggregation_temporality
        if isinstance(before.data, Sum):
            assert isinstance(after.data, Sum)
            assert after.data.is_monotonic is before.data.is_monotonic
    assert (
        MARKER.encode()
        not in encode_metrics(safe_metrics_data(_data(*metrics))).SerializeToString()
    )
    assert safe[0].data.data_points[0].value == -3  # type: ignore[union-attr]


def test_fixed_metadata_cannot_merge_different_original_instruments() -> None:
    first = _counter()
    second = replace(first, unit="different", description="different")
    assert not safe_metrics_data(_data(first, second)).resource_metrics


def test_http_catalog_matches_actual_registered_application_without_starting_lifespan() -> None:
    from gridcrew_api.app import create_app
    from gridcrew_config import Settings
    from starlette.routing import Route

    # Route construction only: no environment reads, runtime or lifespan.
    app = create_app(Settings.model_construct())
    routes = {route.path for route in app.routes if isinstance(route, Route)}
    assert HTTP_ROUTES == routes | {"unmatched"}


def test_activity_and_dispatcher_catalogs_match_actual_producer_directories() -> None:
    from gridcrew_dispatcher.observation import LABEL_VALUES, METRICS, POINT_LABELS
    from gridcrew_observability.privacy import ACTIVITY_OPERATIONS
    from gridcrew_temporal_workflows.activity_observation import OPERATIONS

    assert ACTIVITY_OPERATIONS == set(OPERATIONS.values())
    assert len(INSTRUMENTS) == 41
    for name, (_, unit) in METRICS.items():
        spec = INSTRUMENTS["gridcrew.m2." + name]
        assert spec.unit == unit
        assert set(spec.labels) == POINT_LABELS.get(name, frozenset())
        assert all(values <= LABEL_VALUES[key] for key, values in spec.labels.items())


@pytest.mark.parametrize("kind", ["resource", "scope"])
def test_projection_collisions_reject_all_ambiguous_sources(kind: str) -> None:
    one = _data(_counter()).resource_metrics[0]
    if kind == "resource":
        other = replace(one, resource=Resource({**RESOURCE.attributes, "body": MARKER}))
        original = MetricsData((one, other))
    else:
        other_scope = replace(
            one.scope_metrics[0], scope=InstrumentationScope("gridcrew", version=MARKER)
        )
        original = MetricsData((replace(one, scope_metrics=(*one.scope_metrics, other_scope)),))
    assert not safe_metrics_data(original).resource_metrics
    assert not encode_metrics(safe_metrics_data(original)).resource_metrics


@pytest.mark.parametrize("result", list(MetricExportResult))
def test_exporter_preserves_preferences_results_timeouts_kwargs_flush_shutdown(
    result: MetricExportResult,
) -> None:
    class Downstream(MetricExporter):
        def __init__(self) -> None:
            super().__init__({Counter: AggregationTemporality.DELTA}, {Counter: SumAggregation()})
            self.calls: list[tuple[str, float, dict[str, Any]]] = []

        def export(
            self, metrics_data: MetricsData, timeout_millis: float = 10000, **kwargs: Any
        ) -> MetricExportResult:
            assert not metrics_data.resource_metrics
            self.calls.append(("export", timeout_millis, kwargs))
            return result

        def force_flush(self, timeout_millis: float = 10000) -> bool:
            self.calls.append(("flush", timeout_millis, {}))
            return False

        def shutdown(self, timeout_millis: float = 30000, **kwargs: Any) -> None:
            self.calls.append(("shutdown", timeout_millis, kwargs))

    downstream = Downstream()
    exporter = PrivacyMetricExporter(downstream)
    assert exporter._preferred_temporality is downstream._preferred_temporality
    assert exporter._preferred_aggregation is downstream._preferred_aggregation
    assert exporter.export(_data(_counter(name=MARKER)), 123, marker=1) is result
    assert exporter.force_flush(234) is False
    exporter.shutdown(345, marker=2)
    assert downstream.calls == [
        ("export", 123, {"marker": 1}),
        ("flush", 234, {}),
        ("shutdown", 345, {"marker": 2}),
    ]


def test_real_sdk_measurements_remain_unchanged_while_invalid_labels_never_reach_wire() -> None:
    reader = InMemoryMetricReader()
    provider = MeterProvider(metric_readers=[reader], resource=RESOURCE)
    try:
        meter = provider.get_meter("gridcrew", version=MARKER, schema_url=MARKER)
        counter = meter.create_counter(
            "gridcrew.model.exchange.attempts", unit="{attempt}", description=MARKER
        )
        counter.add(3, {"provider": "ark", "outcome": "received"})
        counter.add(7, {"provider": "ark", "outcome": "received", "body": MARKER})
        data = reader.get_metrics_data()
        assert data is not None
        assert len(_metrics(data)[0].data.data_points) == 2
        safe = safe_metrics_data(data)
        assert len(_metrics(safe)[0].data.data_points) == 1
        encoded = encode_metrics(safe)
        assert MARKER.encode() not in encoded.SerializeToString()
        assert (
            encoded.resource_metrics[0].scope_metrics[0].metrics[0].sum.data_points[0].as_int == 3
        )
        assert len(_metrics(data)[0].data.data_points) == 2
    finally:
        provider.shutdown()
