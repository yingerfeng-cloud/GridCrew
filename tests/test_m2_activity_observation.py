from __future__ import annotations

from contextlib import AbstractContextManager
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from gridcrew_contracts import TaskWorkflowInput
from gridcrew_observability.activity import ActivityTelemetry
from gridcrew_temporal_workflows.activity_observation import (
    OPERATIONS,
    ActivityObservation,
    ActivityObservationInterceptor,
    uuid_references,
)
from gridcrew_temporal_workflows.constants import TASK_PREPARE_ACTIVITY_NAME
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader, NumberDataPoint
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode
from temporalio import activity
from temporalio.worker import ActivityInboundInterceptor, ExecuteActivityInput


class _Execute(ActivityInboundInterceptor):
    def __init__(self, result: object) -> None:
        self.result = result
        self.calls = 0

    async def execute_activity(self, input: ExecuteActivityInput) -> Any:
        self.calls += 1
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


@pytest.mark.parametrize("failed", [False, True])
async def test_actual_attempt_hook_records_only_allowlisted_references_and_labels(
    monkeypatch: pytest.MonkeyPatch, failed: bool
) -> None:
    reader = InMemoryMetricReader()
    meter_provider = MeterProvider(metric_readers=[reader])
    exporter = InMemorySpanExporter()
    trace_provider = TracerProvider()
    trace_provider.add_span_processor(SimpleSpanProcessor(exporter))
    telemetry = ActivityTelemetry(
        trace_provider.get_tracer("test"), meter_provider.get_meter("test")
    )
    request = TaskWorkflowInput(
        tenant_id=uuid4(), task_id=uuid4(), correlation_id="protected-marker", trace_id="a" * 32
    )
    info = SimpleNamespace(
        activity_type=TASK_PREPARE_ACTIVITY_NAME,
        activity_id="activity-1",
        workflow_id="workflow-1",
        workflow_run_id="run-1",
        workflow_namespace="test",
        attempt=2,
    )
    monkeypatch.setattr(activity, "info", lambda: info)
    error = RuntimeError("protected-marker")
    delegate = _Execute(error if failed else request)
    inbound = ActivityObservationInterceptor(telemetry).intercept_activity(delegate)
    input = ExecuteActivityInput(fn=lambda: None, args=[request], executor=None, headers={})
    if failed:
        with pytest.raises(RuntimeError) as raised:
            await inbound.execute_activity(input)
        assert raised.value is error
    else:
        assert await inbound.execute_activity(input) is request
    assert delegate.calls == 1
    span = exporter.get_finished_spans()[0]
    assert span.name == "gridcrew.activity.task.prepare"
    assert span.attributes is not None
    assert span.attributes["gridcrew.task_id"] == str(request.task_id)
    assert span.attributes["temporalRunID"] == "run-1"
    assert span.attributes["gridcrew.activity.attempt"] == 2
    assert "protected-marker" not in str(span.attributes)
    assert not span.events
    assert span.status.description is None
    assert (span.status.status_code is StatusCode.ERROR) is failed
    data = reader.get_metrics_data()
    assert data is not None
    points = [
        (metric.name, point)
        for resource in data.resource_metrics
        for scope in resource.scope_metrics
        for metric in scope.metrics
        for point in metric.data.data_points
    ]
    assert {name for name, _ in points} == {
        "gridcrew.activity.attempts",
        "gridcrew.activity.retries",
        "gridcrew.activity.duration",
    }
    for _, point in points:
        assert point.attributes is not None
        assert set(point.attributes) <= {"operation", "outcome"}
        operation = point.attributes["operation"]
        assert isinstance(operation, str) and operation in OPERATIONS.values()
    retry = next(point for name, point in points if name.endswith("retries"))
    assert isinstance(retry, NumberDataPoint) and retry.value == 1
    trace_provider.shutdown()
    meter_provider.shutdown()


def test_untyped_payloads_are_not_inspected() -> None:
    assert uuid_references({"task_id": uuid4(), "values": "protected-marker"}) == {}
    assert uuid_references(SimpleNamespace(task_id=uuid4())) == {}


@pytest.mark.parametrize("failed", [False, True])
def test_metric_failure_does_not_change_the_actual_operation_outcome(
    monkeypatch: pytest.MonkeyPatch, failed: bool
) -> None:
    reader = InMemoryMetricReader()
    meters = MeterProvider(metric_readers=[reader])
    traces = TracerProvider()
    telemetry = ActivityTelemetry(traces.get_tracer("test"), meters.get_meter("test"))

    def unavailable(*args: object, **kwargs: object) -> None:
        raise RuntimeError("metric adapter unavailable")

    monkeypatch.setattr(telemetry._attempts, "add", unavailable)
    original = RuntimeError("original operation exception")
    if failed:
        with pytest.raises(RuntimeError) as raised:
            with telemetry.observe("task.prepare", {}, 1):
                raise original
        assert raised.value is original
    else:
        with telemetry.observe("task.prepare", {}, 1):
            pass
    traces.shutdown()
    meters.shutdown()


async def test_unregistered_activity_is_not_given_unbounded_metric_labels(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(activity, "info", lambda: SimpleNamespace(activity_type="protected-marker"))

    class MustNotObserve:
        def observe(
            self, operation: str, references: dict[str, str], attempt: int
        ) -> AbstractContextManager[ActivityObservation]:
            raise AssertionError("unknown activity must not create telemetry")

    result = object()
    next = _Execute(result)
    inbound = ActivityObservationInterceptor(MustNotObserve()).intercept_activity(next)
    assert (
        await inbound.execute_activity(
            ExecuteActivityInput(fn=lambda: None, args=[], executor=None, headers={})
        )
        is result
    )
