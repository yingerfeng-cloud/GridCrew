"""Real sender/HTTP adapter with explicit SQL, credentials, counter and provider response ports."""

import asyncio
import json
from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import httpx
import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_model_gateway.http_transport import HttpModelTransport
from gridcrew_observability.model import ModelExchangeObservation, ModelTelemetry
from gridcrew_observability.privacy import PrivacySpanExporter
from gridcrew_worker_agent.model_telemetry import ObservedModelTransport
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader, NumberDataPoint
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from tests.fixtures.m3_cognitive_invocation import CognitiveInvocationFixture
from tests.fixtures.m3_model_observations import wire_fixture
from tests.fixtures.m3_model_sending import prepared_exchange


@pytest.fixture
def telemetry() -> Iterator[tuple[ModelTelemetry, InMemorySpanExporter, InMemoryMetricReader]]:
    exporter = InMemorySpanExporter()
    traces = TracerProvider()
    traces.add_span_processor(SimpleSpanProcessor(PrivacySpanExporter(exporter)))
    reader = InMemoryMetricReader()
    meters = MeterProvider(metric_readers=[reader])
    try:
        yield ModelTelemetry(traces.get_tracer("test"), meters.get_meter("test")), exporter, reader
    finally:
        traces.shutdown()
        meters.shutdown()


def attempt_count(reader: InMemoryMetricReader) -> int:
    data = reader.get_metrics_data()
    assert data is not None
    points = [
        point
        for resource in data.resource_metrics
        for scope in resource.scope_metrics
        for metric in scope.metrics
        if metric.name == "gridcrew.model.exchange.attempts"
        for point in metric.data.data_points
    ]
    assert all(isinstance(point, NumberDataPoint) for point in points)
    return sum(int(point.value) for point in points if isinstance(point, NumberDataPoint))


@pytest.mark.parametrize("primary", [True, False])
@pytest.mark.parametrize("mode", ["received", "rate_limited", "http_error", "malformed"])
async def test_both_adapter_profiles_keep_original_exchange_and_finite_protocol_results(
    telemetry: tuple[ModelTelemetry, InMemorySpanExporter, InMemoryMetricReader],
    primary: bool,
    mode: str,
) -> None:
    model, exporter, reader = telemetry
    prepared, send = prepared_exchange(primary=primary)
    _, original = wire_fixture()
    body = json.loads(original)
    body["model"] = prepared.target.model
    raw = (
        b"synthetic-private-malformed-response"
        if mode == "malformed"
        else json.dumps(body).encode()
    )
    status = 429 if mode == "rate_limited" else 503 if mode == "http_error" else 200
    posts = 0

    async def reply(request: httpx.Request) -> httpx.Response:
        nonlocal posts
        posts += 1
        assert (
            request.method == "POST"
            and json.loads(request.content)["model"] == prepared.target.model
        )
        return httpx.Response(status, stream=httpx.ByteStream(raw))

    transport = ObservedModelTransport(
        HttpModelTransport(transport=httpx.MockTransport(reply)), model
    )
    transport.validate(prepared)
    captured = await transport.exchange(prepared, send)
    assert captured.body == raw and captured.context.send == send
    assert captured.context.request == prepared.request and captured.context.http_status == status
    assert posts == attempt_count(reader) == 1
    spans = exporter.get_finished_spans()
    assert len(spans) == 1
    attributes = spans[0].attributes or {}
    assert attributes["gridcrew.model.provider"] == ("bailian" if primary else "ark")
    assert attributes["gridcrew.model.outcome"] == (
        "invalid_response" if mode == "malformed" else mode
    )
    assert "synthetic-private" not in spans[0].to_json()


@pytest.mark.parametrize(
    "mode", ["received", "timeout", "adapter_bug", "cancelled", "pre_send_denied"]
)
async def test_actual_sender_observes_one_exchange_without_changing_recovery_or_cancellation(
    monkeypatch: pytest.MonkeyPatch,
    telemetry: tuple[ModelTelemetry, InMemorySpanExporter, InMemoryMetricReader],
    mode: str,
) -> None:
    model, exporter, reader = telemetry
    f = CognitiveInvocationFixture(monkeypatch)
    started = asyncio.Event()

    async def reply(request: httpx.Request) -> httpx.Response:
        if mode == "cancelled":
            f.posts += 1
            started.set()
            await asyncio.Event().wait()
        if mode == "adapter_bug":
            f.posts += 1
            raise RuntimeError("synthetic-private-adapter-marker")
        return await f.reply(request)

    f.sender._transport = ObservedModelTransport(
        HttpModelTransport(transport=httpx.MockTransport(reply)), model
    )
    if mode == "timeout":
        f.reply_error = httpx.ReadTimeout("synthetic-private-adapter-marker")
    if mode == "pre_send_denied":
        f.sender._preparer = cast(
            Any, SimpleNamespace(prepare=AsyncMock(side_effect=AuthorizationDenied()))
        )
    try:
        if mode == "cancelled":
            running = asyncio.create_task(f.gateway.invoke(f.prepared.request))
            await asyncio.wait_for(started.wait(), timeout=3)
            running.cancel()
            with pytest.raises(asyncio.CancelledError):
                await running
        elif mode in {"adapter_bug", "pre_send_denied"}:
            with pytest.raises(InvalidMutation if mode == "adapter_bug" else AuthorizationDenied):
                await f.gateway.invoke(f.prepared.request)
        else:
            result = await f.gateway.invoke(f.prepared.request)
            assert result.state == ("candidate" if mode == "received" else "unknown")
        spans = exporter.get_finished_spans()
        if mode == "pre_send_denied":
            assert not spans and f.posts == 0 and not f.evidence
            return
        assert f.posts == attempt_count(reader) == len(spans) == 1
        attributes = spans[0].attributes or {}
        assert attributes["gridcrew.call_id"] == str(f.call.id)
        assert attributes["gridcrew.task_id"] == str(f.prepared.request.context.owner_id)
        assert (
            attributes["gridcrew.model.outcome"]
            == {
                "received": "received",
                "timeout": "unknown",
                "adapter_bug": "interrupted",
                "cancelled": "cancelled",
            }[mode]
        )
        assert "synthetic-private" not in spans[0].to_json()
        before = (f.posts, len(f.evidence), len(f.receipts), len(spans), attempt_count(reader))
        recovered = await f.gateway.invoke(f.prepared.request)
        assert recovered.state == ("candidate" if mode == "received" else "unknown")
        assert (
            f.posts,
            len(f.evidence),
            len(f.receipts),
            len(exporter.get_finished_spans()),
            attempt_count(reader),
        ) == before
    finally:
        await f.http.aclose()


@pytest.mark.parametrize("failure", ["start", "finish", "metric"])
async def test_telemetry_fault_never_masks_a_received_response_or_enables_another_send(
    monkeypatch: pytest.MonkeyPatch,
    telemetry: tuple[ModelTelemetry, InMemorySpanExporter, InMemoryMetricReader],
    failure: str,
) -> None:
    model, _, _ = telemetry
    f = CognitiveInvocationFixture(monkeypatch)

    @contextmanager
    def broken(*args: object) -> Iterator[ModelExchangeObservation]:
        if failure == "start":
            raise RuntimeError("synthetic-private-observation-fault")
        yield ModelExchangeObservation()
        raise RuntimeError("synthetic-private-observation-fault")

    def unavailable(*args: object, **kwargs: object) -> None:
        raise RuntimeError("synthetic-private-observation-fault")

    if failure == "metric":
        monkeypatch.setattr(model._attempts, "add", unavailable)
    else:
        monkeypatch.setattr(model, "observe", broken)
    f.sender._transport = ObservedModelTransport(f.sender._transport, model)
    try:
        first = await f.gateway.invoke(f.prepared.request)
        assert first.state == "candidate" and f.posts == 1
        assert await f.gateway.invoke(f.prepared.request) == first and f.posts == 1
    finally:
        await f.http.aclose()
