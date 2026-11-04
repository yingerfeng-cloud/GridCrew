"""Bounded timeout facts reach the existing private exchange span; no network or DB."""

from typing import Any, cast

import httpx
import pytest
from gridcrew_model_gateway.http_transport import HttpModelTransport
from gridcrew_model_gateway.transport_receipt import normalize_transport_receipt
from gridcrew_observability.model import ModelTelemetry, observe_model_timeout
from gridcrew_observability.privacy import safe_attributes
from gridcrew_worker_agent import factory
from gridcrew_worker_agent.model_telemetry import ObservedModelTransport
from gridcrew_worker_agent.reference_cognition import (
    ReferenceCognitiveBindings,
    prepared_reference_cognitive_activities,
)
from opentelemetry import trace
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from sqlalchemy.ext.asyncio import AsyncEngine
from temporalio.client import Client

from scripts.generate_openapi import generated_settings
from tests.fixtures.m3_cognitive_composition import closed_bindings
from tests.fixtures.m3_cognitive_invocation import CognitiveInvocationFixture
from tests.fixtures.m3_model_sending import prepared_exchange
from tests.test_m3_model_telemetry import telemetry as telemetry

PREFIX = "gridcrew.model.timeout."


@pytest.mark.parametrize(
    "error,kind",
    [
        (httpx.ConnectTimeout, "connect"),
        (httpx.PoolTimeout, "pool"),
        (httpx.ReadTimeout, "read"),
        (httpx.WriteTimeout, "write"),
        (httpx.TimeoutException, "other"),
    ],
)
async def test_timeout_callback_reaches_private_existing_span_without_wire_changes(
    telemetry: tuple[ModelTelemetry, InMemorySpanExporter, InMemoryMetricReader],
    error: type[httpx.TimeoutException],
    kind: str,
) -> None:
    model, exporter, _ = telemetry
    prepared, send = prepared_exchange()
    marker = "synthetic-secret-timeout-message-prompt-url"
    calls = 0

    async def fail(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise error(marker + str(request.url) + request.content.decode(), request=request)

    transport = HttpModelTransport(
        transport=httpx.MockTransport(fail), observer=observe_model_timeout
    )
    captured = await ObservedModelTransport(transport, model).exchange(prepared, send)
    receipt = normalize_transport_receipt(captured.context, captured.body)
    assert calls == 1 and receipt.outcome == "unknown" and receipt.cost.status == "unknown"
    assert receipt.error is not None and receipt.error.reason_code == "model.timeout"
    assert receipt.usage.input_tokens is None and receipt.response is None
    spans = exporter.get_finished_spans()
    assert len(spans) == 1 and spans[0].name == "gridcrew.model.exchange"
    attributes = spans[0].attributes or {}
    assert attributes[PREFIX + "kind"] == kind
    assert attributes[PREFIX + "phase"] == "request"
    window = cast(float, attributes[PREFIX + "window_seconds"])
    assert 0 < window <= 60
    assert attributes[PREFIX + "connect_cap_seconds"] == min(15, window)
    assert 0 <= cast(float, attributes[PREFIX + "elapsed_seconds"]) < 60
    assert attributes["gridcrew.model.outcome"] == "unknown"
    exported = spans[0].to_json()
    assert not spans[0].events and spans[0].status.description is None
    assert marker not in exported and prepared.target.base_url not in exported
    assert "software-only-credential" not in exported and "Timeout" not in exported


@pytest.mark.parametrize("reference", [False, True])
@pytest.mark.parametrize("observed", [False, True])
async def test_both_factories_wire_observer_only_with_existing_model_telemetry(
    monkeypatch: pytest.MonkeyPatch, reference: bool, observed: bool
) -> None:
    fixture = CognitiveInvocationFixture(monkeypatch)
    try:
        bindings = closed_bindings(fixture)
        model = cast(ModelTelemetry, object()) if observed else None
        if reference:
            graph = prepared_reference_cognitive_activities(
                generated_settings(),
                cast(AsyncEngine, None),
                cast(Client, None),
                ReferenceCognitiveBindings(
                    bindings.collector, bindings.inventory, bindings.connector_targets
                ),
                telemetry=model,
                enabled=True,
            )
        else:
            graph = factory.cognitive_activities(
                generated_settings(),
                cast(AsyncEngine, None),
                cast(Client, None),
                bindings,
                telemetry=model,
            )
        transport = cast(Any, graph._runtime._models)._sender._transport
        if observed:
            assert isinstance(transport, ObservedModelTransport)
            transport = transport._transport
        assert isinstance(transport, HttpModelTransport)
        assert transport._observer is (observe_model_timeout if observed else None)
        assert transport._estimated_inputs_enabled is reference
        assert not bindings.inventory.calls_enabled and fixture.posts == 0 and not fixture.evidence
    finally:
        await fixture.http.aclose()


def test_observer_does_not_create_or_pollute_a_parent_span(
    telemetry: tuple[ModelTelemetry, InMemorySpanExporter, InMemoryMetricReader],
) -> None:
    model, exporter, _ = telemetry
    observe_model_timeout("read", "body", 60, 5, 1)
    assert not exporter.get_finished_spans()
    with model._tracer.start_as_current_span("gridcrew.activity.agent.cognition"):
        observe_model_timeout("read", "body", 60, 5, 1)
    assert not any(k.startswith(PREFIX) for k in exporter.get_finished_spans()[0].attributes or {})


@pytest.mark.parametrize("kind", ["connect", "pool", "read", "write", "overall", "other"])
def test_all_finite_timeout_kinds_survive_privacy(
    telemetry: tuple[ModelTelemetry, InMemorySpanExporter, InMemoryMetricReader], kind: str
) -> None:
    model, exporter, _ = telemetry
    with model.observe("openai", {}, 1):
        observe_model_timeout(kind, "body", 60, 5, 5.125)
    attributes = exporter.get_finished_spans()[0].attributes or {}
    assert attributes[PREFIX + "kind"] == kind and attributes[PREFIX + "phase"] == "body"
    assert attributes[PREFIX + "elapsed_seconds"] == 5.125


@pytest.mark.parametrize(
    "key,value",
    [
        ("kind", "synthetic-private-url-key-body"),
        ("phase", "https://private.invalid/"),
        ("window_seconds", True),
        ("window_seconds", 0),
        ("window_seconds", 61),
        ("connect_cap_seconds", 16),
        ("elapsed_seconds", -1),
        ("elapsed_seconds", float("nan")),
        ("elapsed_seconds", float("inf")),
        ("elapsed_seconds", 1e13),
    ],
)
def test_privacy_drops_untrusted_timeout_values(key: str, value: Any) -> None:
    assert safe_attributes({PREFIX + key: value}) == {}


@pytest.mark.parametrize("error", [RuntimeError, KeyboardInterrupt])
def test_observer_fault_cannot_escape_or_change_business_control(
    monkeypatch: pytest.MonkeyPatch,
    telemetry: tuple[ModelTelemetry, InMemorySpanExporter, InMemoryMetricReader],
    error: type[BaseException],
) -> None:
    model, exporter, _ = telemetry

    def broken() -> None:
        raise error("synthetic-private-hook-fault")

    with model.observe("openai", {}, 1):
        with monkeypatch.context() as scope:
            scope.setattr(trace, "get_current_span", broken)
            observe_model_timeout("connect", "request", 60, 5, 5)
    assert not any(k.startswith(PREFIX) for k in exporter.get_finished_spans()[0].attributes or {})
