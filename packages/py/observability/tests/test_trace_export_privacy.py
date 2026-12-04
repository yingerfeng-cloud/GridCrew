"""Actual locked OTLP wire checks; these are software export-boundary proofs only."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from copy import copy

import pytest
from gridcrew_observability.privacy import PrivacySpanExporter
from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.common.v1.common_pb2 import KeyValue
from opentelemetry.proto.trace.v1.trace_pb2 import Span as WireSpan
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, SpanLimits, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import (
    Link,
    NonRecordingSpan,
    SpanContext,
    SpanKind,
    Status,
    StatusCode,
    TraceFlags,
    TraceState,
    set_span_in_context,
)

BODY = "synthetic-otlp-private-body"
TASK = "11111111-2222-4333-8444-555555555555"
INSTANCE = "22222222-3333-4444-8555-abcdefabcdef"


def _wire(spans: Sequence[ReadableSpan]) -> ExportTraceServiceRequest:
    # The exact encoder used by the locked OTLP exporter, followed by wire decoding.
    payload = encode_spans(spans).SerializeToString()
    return ExportTraceServiceRequest.FromString(payload)


def _attributes(values: Iterable[KeyValue]) -> dict[str, object]:
    result: dict[str, object] = {}
    for item in values:
        assert item.key not in result
        kind = item.value.WhichOneof("value")
        assert kind in {"string_value", "bool_value", "int_value", "double_value"}
        assert kind is not None
        result[item.key] = getattr(item.value, kind)
    return result


def _spans(wire: ExportTraceServiceRequest) -> list[WireSpan]:
    return [
        span
        for resource in wire.resource_spans
        for scope in resource.scope_spans
        for span in scope.spans
    ]


@contextmanager
def _recording(
    resource: Resource, *, limits: SpanLimits | None = None
) -> Iterator[tuple[TracerProvider, InMemorySpanExporter, InMemorySpanExporter]]:
    raw, safe = InMemorySpanExporter(), InMemorySpanExporter()
    provider = TracerProvider(resource=resource, span_limits=limits)
    provider.add_span_processor(SimpleSpanProcessor(raw))
    provider.add_span_processor(SimpleSpanProcessor(PrivacySpanExporter(safe)))
    try:
        yield provider, raw, safe
    finally:
        provider.shutdown()


def test_wire_projects_every_resource_scope_and_error_carrier_without_rewriting_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OTEL_EXPERIMENTAL_RESOURCE_DETECTORS", "")
    monkeypatch.setenv("OTEL_RESOURCE_ATTRIBUTES", f"private.env={BODY}-environment")
    monkeypatch.setenv("OTEL_SERVICE_NAME", BODY + "-environment-service")
    resource = Resource.create(
        {
            "service.name": "gridcrew-api",
            "deployment.environment.name": "test",
            "service.instance.id": INSTANCE,
            BODY + "-resource-key": BODY + "-resource-value",
        },
        schema_url="https://synthetic.invalid/" + BODY + "-resource-schema",
    )
    parent = SpanContext(
        0x1234, 0x5678, True, TraceFlags(1), TraceState([("private", BODY + "-tracestate")])
    )
    linked = SpanContext(
        0x1111,
        0x2222,
        True,
        TraceFlags(1),
        TraceState([("private", BODY + "-link-tracestate")]),
    )
    original = RuntimeError(BODY + "-error")
    with _recording(resource) as (provider, before, after):
        tracer = provider.get_tracer(
            BODY + "-scope-name",
            BODY + "-scope-version",
            schema_url="https://synthetic.invalid/" + BODY + "-scope-schema",
            attributes={BODY + "-scope-key": BODY + "-scope-value"},
        )
        with pytest.raises(RuntimeError) as caught:
            with tracer.start_as_current_span(
                "gridcrew.model.exchange",
                kind=SpanKind.CLIENT,
                context=set_span_in_context(NonRecordingSpan(parent)),
                attributes={"gridcrew.task_id": TASK, "body": BODY + "-span"},
                links=[Link(linked, {"task_id": TASK, "body": BODY + "-link"})],
            ) as live:
                live.add_event(BODY + "-event", {"body": BODY + "-event-body"})
                raise original
        assert caught.value is original and str(original) == BODY + "-error"
        raw, safe = before.get_finished_spans()[0], after.get_finished_spans()[0]
        original_wire = _wire((raw,))
        original_bytes = original_wire.SerializeToString()
        raw_resource = original_wire.resource_spans[0]
        raw_scope = raw_resource.scope_spans[0]
        raw_span = raw_scope.spans[0]
        assert _attributes(raw_resource.resource.attributes)["private.env"] == BODY + "-environment"
        assert (
            _attributes(raw_resource.resource.attributes)[BODY + "-resource-key"]
            == BODY + "-resource-value"
        )
        assert raw_resource.schema_url.endswith(BODY + "-resource-schema")
        assert raw_scope.scope.name == BODY + "-scope-name"
        assert raw_scope.scope.version == BODY + "-scope-version"
        assert raw_scope.schema_url.endswith(BODY + "-scope-schema")
        assert _attributes(raw_scope.scope.attributes) == {
            BODY + "-scope-key": BODY + "-scope-value"
        }
        assert raw_span.trace_state == "private=" + BODY + "-tracestate"
        assert _attributes(raw_span.attributes)["body"] == BODY + "-span"
        assert _attributes(raw_span.links[0].attributes)["body"] == BODY + "-link"
        assert raw.links[0].context.trace_state.get("private") == BODY + "-link-tracestate"
        # SDK 1.44.0 does not encode link TraceState. Do not claim a negative proves filtering.
        assert raw_span.links[0].trace_state == ""
        assert raw_span.events[0].name == BODY + "-event"
        assert _attributes(raw_span.events[1].attributes)["exception.message"] == str(original)
        assert BODY in raw_span.status.message

        projected = _wire((safe,))
        result_resource = projected.resource_spans[0]
        result_scope = result_resource.scope_spans[0]
        result = result_scope.spans[0]
        assert _attributes(result_resource.resource.attributes) == {
            "service.name": "gridcrew-api",
            "deployment.environment.name": "test",
            "service.instance.id": INSTANCE,
        }
        assert result_resource.schema_url == result_scope.schema_url == ""
        assert result_scope.scope.name == "observation"
        assert result_scope.scope.version == "" and not result_scope.scope.attributes
        assert _attributes(result.attributes) == {"gridcrew.task_id": TASK}
        assert len(result.events) == 1 and result.events[0].name == "exception"
        assert _attributes(result.events[0].attributes) == {
            "exception.type": "RuntimeError",
            "exception.escaped": False,
        }
        assert result.events[0].time_unix_nano == raw_span.events[1].time_unix_nano
        assert len(result.links) == 1
        assert _attributes(result.links[0].attributes) == {"task_id": TASK}
        assert result.trace_state == result.links[0].trace_state == ""
        assert result.status.code == raw_span.status.code == 2 and result.status.message == ""
        for field in (
            "trace_id",
            "span_id",
            "parent_span_id",
            "name",
            "kind",
            "start_time_unix_nano",
            "end_time_unix_nano",
            "flags",
        ):
            assert getattr(result, field) == getattr(raw_span, field)
        for field in ("trace_id", "span_id", "flags"):
            assert getattr(result.links[0], field) == getattr(raw_span.links[0], field)
        safe_context = safe.get_span_context()
        assert safe_context is not None and not safe_context.trace_state
        assert _wire((raw,)).SerializeToString() == original_bytes
        assert raw.resource is resource
        assert str(original) == BODY + "-error"
        # Supplemental only: exact protobuf field assertions above establish the contract.
        assert BODY.encode() not in projected.SerializeToString()


@pytest.mark.parametrize("environment", ["development", "test", "production"])
@pytest.mark.parametrize("scope_name", ["gridcrew", "gridcrew-noop"])
def test_wire_retains_registered_resource_and_scope(environment: str, scope_name: str) -> None:
    resource = Resource(
        {
            "service.name": "gridcrew-worker-agent",
            "deployment.environment.name": environment,
            "service.instance.id": INSTANCE,
        }
    )
    with _recording(resource) as (provider, before, after):
        provider.get_tracer(scope_name).start_span("gridcrew.model.exchange", start_time=100).end(
            200
        )
        raw_wire, wire = _wire(before.get_finished_spans()), _wire(after.get_finished_spans())
        assert _attributes(wire.resource_spans[0].resource.attributes) == dict(resource.attributes)
        scope = wire.resource_spans[0].scope_spans[0]
        assert scope.scope.name == scope_name and scope.scope.version == ""
        assert not scope.scope.attributes and scope.schema_url == ""
        assert _spans(wire)[0] == _spans(raw_wire)[0]


@pytest.mark.parametrize("instance", [BODY, INSTANCE.upper(), INSTANCE.replace("-", "")])
def test_wire_rejects_unregistered_resource_values_and_invalid_instance(instance: str) -> None:
    resource = Resource(
        {"service.name": BODY, "deployment.environment.name": BODY, "service.instance.id": instance}
    )
    with _recording(resource) as (provider, before, after):
        provider.get_tracer(BODY).start_span(BODY).end()
        raw = _wire(before.get_finished_spans())
        assert _attributes(raw.resource_spans[0].resource.attributes) == dict(resource.attributes)
        wire = _wire(after.get_finished_spans())
        assert _attributes(wire.resource_spans[0].resource.attributes) == {
            "service.name": "gridcrew-unclassified-service",
        }
        assert wire.resource_spans[0].scope_spans[0].scope.name == "observation"
        assert _spans(wire)[0].name == "observation"


def test_wire_supports_legacy_missing_scope_without_mutating_recorded_span() -> None:
    with _recording(Resource({"service.name": "gridcrew-api"})) as (provider, before, _):
        provider.get_tracer("gridcrew").start_span("gridcrew.model.exchange").end()
        raw = before.get_finished_spans()[0]
        # Copy actual provider output to model the optional legacy SDK scope field only.
        legacy = copy(raw)
        legacy._instrumentation_scope = None
        original = _wire((legacy,)).SerializeToString()
        downstream = InMemorySpanExporter()
        PrivacySpanExporter(downstream).export((legacy,))
        wire = _wire(downstream.get_finished_spans())
        scope = wire.resource_spans[0].scope_spans[0]
        # Locked SDK emits an empty scope message for None, not an absent field.
        assert scope.scope.ListFields() == [] and scope.schema_url == ""
        assert len(scope.spans) == 1
        assert _wire((legacy,)).SerializeToString() == original
        assert raw.instrumentation_scope is not None and legacy.instrumentation_scope is None


def test_wire_keeps_all_spans_when_distinct_resources_and_scopes_project_equal() -> None:
    raw_spans: list[ReadableSpan] = []
    for ordinal in range(2):
        resource = Resource({"service.name": "gridcrew-api", "private": f"{BODY}-{ordinal}"})
        with _recording(resource) as (provider, before, _):
            provider.get_tracer(f"{BODY}-{ordinal}").start_span("gridcrew.model.exchange").end()
            raw_spans.extend(before.get_finished_spans())
    original = _wire(raw_spans).SerializeToString()
    assert len(_wire(raw_spans).resource_spans) == 2
    downstream = InMemorySpanExporter()
    PrivacySpanExporter(downstream).export(raw_spans)
    wire = _wire(downstream.get_finished_spans())
    assert len(wire.resource_spans) == len(wire.resource_spans[0].scope_spans) == 1
    assert len(_spans(wire)) == 2
    assert {span.span_id for span in _spans(wire)} == {
        span.span_id for span in _spans(_wire(raw_spans))
    }
    assert _wire(raw_spans).SerializeToString() == original


def test_wire_preserves_actual_sdk_drop_counts_including_event_and_link_attributes() -> None:
    limits = SpanLimits(
        max_span_attributes=2,
        max_events=1,
        max_links=1,
        max_event_attributes=2,
        max_link_attributes=1,
    )
    resource = Resource({"service.name": "gridcrew-api"})
    linked = SpanContext(3, 4, True, TraceFlags(1))
    with _recording(resource, limits=limits) as (provider, before, after):
        span = provider.get_tracer("gridcrew").start_span(
            "gridcrew.model.exchange",
            start_time=100,
            attributes={"private.first": BODY, "private.last": BODY, "task_id": TASK},
            links=[Link(linked), Link(linked, {"private": BODY, "task_id": TASK})],
        )
        span.add_event("exception", {"exception.type": "RuntimeError"}, timestamp=110)
        span.add_event(
            "exception",
            {"private": BODY, "exception.type": "ValueError", "exception.escaped": True},
            timestamp=120,
        )
        span.set_status(Status(StatusCode.ERROR, BODY))
        span.end(200)
        raw, safe = (
            _spans(_wire(before.get_finished_spans()))[0],
            _spans(_wire(after.get_finished_spans()))[0],
        )
        assert (
            raw.dropped_attributes_count == raw.dropped_events_count == raw.dropped_links_count == 1
        )
        assert raw.events[0].dropped_attributes_count == raw.links[0].dropped_attributes_count == 1
        assert (
            safe.dropped_attributes_count
            == safe.dropped_events_count
            == safe.dropped_links_count
            == 1
        )
        assert (
            safe.events[0].dropped_attributes_count == safe.links[0].dropped_attributes_count == 1
        )
        assert (
            _attributes(safe.attributes)
            == _attributes(safe.links[0].attributes)
            == {"task_id": TASK}
        )
        assert _attributes(safe.events[0].attributes) == {
            "exception.type": "ValueError",
            "exception.escaped": True,
        }
        assert safe.events[0].time_unix_nano == raw.events[0].time_unix_nano == 120
        assert safe.status.code == raw.status.code == 2 and safe.status.message == ""
