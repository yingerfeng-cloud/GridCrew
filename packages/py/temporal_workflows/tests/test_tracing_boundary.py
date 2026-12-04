"""Actual SDK header codecs and interceptor chains; no business model requests."""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any, cast

import pytest
from gridcrew_observability.tracing import trace_parent_context
from gridcrew_temporal_workflows.tracing import GridCrewTracingInterceptor, TraceOnlyPropagator
from opentelemetry import baggage, context, trace
from opentelemetry.context import Context
from opentelemetry.trace import NonRecordingSpan, NoOpTracer, SpanContext, TraceFlags, TraceState
from temporalio.api.common.v1 import Payload
from temporalio.client import (
    OutboundInterceptor,
    StartWorkflowUpdateWithStartInput,
    WorkflowUpdateHandle,
)
from temporalio.contrib.opentelemetry import TracingInterceptor
from temporalio.converter import PayloadConverter
from temporalio.worker import WorkflowInterceptorClassInput

PARENT = "00-" + "1" * 32 + "-" + "2" * 16 + "-01"
MARKER = "m3-synthetic-protected-trace-value"
HEADER = "_tracer-data"


def dirty_context(*, with_span: bool = True) -> Context:
    ctx = baggage.set_baggage("protected", MARKER, Context())
    if with_span:
        ctx = trace.set_span_in_context(
            NonRecordingSpan(
                SpanContext(
                    trace_id=int("1" * 32, 16),
                    span_id=int("2" * 16, 16),
                    is_remote=False,
                    trace_flags=TraceFlags(1),
                    trace_state=TraceState([("protected", MARKER)]),
                )
            ),
            ctx,
        )
    return ctx


def header(value: object) -> Payload:
    return PayloadConverter.default.to_payloads([value])[0]


def decoded(headers: Mapping[str, Payload]) -> dict[str, str]:
    return cast(dict[str, str], PayloadConverter.default.from_payloads([headers[HEADER]])[0])


def test_actual_sdk_counterexample_and_platform_header_without_global_changes() -> None:
    sdk = TracingInterceptor(NoOpTracer())
    platform = GridCrewTracingInterceptor(NoOpTracer())
    original = {HEADER: header({"baggage": MARKER}), "business": header({"revision": 3})}
    original_bytes = {key: value.SerializeToString() for key, value in original.items()}
    token = context.attach(dirty_context())
    try:
        before = sdk._context_to_headers(original)
        after = platform._context_to_headers(original)
        assert MARKER in before[HEADER].data.decode()
        assert set(decoded(before)) == {"traceparent", "tracestate", "baggage"}
        assert decoded(after) == {"traceparent": PARENT}
        assert after["business"] is original["business"]
        assert sdk.text_map_propagator.fields == {"traceparent", "tracestate", "baggage"}
        assert baggage.get_baggage("protected") == MARKER
        assert {key: value.SerializeToString() for key, value in original.items()} == original_bytes
    finally:
        context.detach(token)


@pytest.mark.parametrize("parent", [PARENT, PARENT[:-2] + "00"])
def test_extract_starts_fresh_preserves_ids_and_sampling_only(parent: str) -> None:
    propagator = TraceOnlyPropagator()
    incoming = {"traceparent": parent, "baggage": "protected=" + MARKER, "tracestate": MARKER}
    token = context.attach(dirty_context())
    try:
        extracted = propagator.extract(incoming, context=dirty_context())
        span = trace.get_current_span(extracted).get_span_context()
        assert span.is_remote and span.trace_id == int("1" * 32, 16)
        assert span.span_id == int("2" * 16, 16)
        assert int(span.trace_flags) == int(parent[-2:], 16)
        assert len(span.trace_state) == 0
        assert not baggage.get_all(extracted)
        actual: dict[str, str] = {}
        propagator.inject(actual, extracted)
        assert actual == {"traceparent": parent}
    finally:
        context.detach(token)


@pytest.mark.parametrize(
    "parent",
    [
        None,
        1,
        "",
        " " + PARENT,
        PARENT + "\n",
        PARENT.replace("1", "A"),
        "01" + PARENT[2:],
        PARENT[:-2] + "03",
        PARENT[:3] + "0" * 32 + PARENT[35:],
        PARENT[:36] + "0" * 16 + PARENT[52:],
        [PARENT, PARENT],
        {"traceparent": PARENT},
    ],
)
def test_invalid_context_matches_existing_transport_boundary_and_is_truthy(parent: object) -> None:
    # A truthy empty parent also closes SDK's activity-context fallback to
    # ambient baggage. Invalid metadata does not fail the business operation.
    platform = GridCrewTracingInterceptor(NoOpTracer())
    ctx = platform._context_from_headers({HEADER: header({"traceparent": parent})})
    assert ctx and not trace.get_current_span(ctx).get_span_context().is_valid
    assert not baggage.get_all(ctx)
    assert not trace.get_current_span(trace_parent_context(parent)).get_span_context().is_valid


def test_missing_activity_header_replaces_ambient_context_in_actual_sdk_span_scope() -> None:
    root = GridCrewTracingInterceptor(NoOpTracer())
    token = context.attach(dirty_context())
    try:
        fresh = root._context_from_headers({})
        with root._start_as_current_span(
            "RunActivity:synthetic", attributes={}, context=fresh, kind=trace.SpanKind.SERVER
        ):
            assert not baggage.get_all()
            assert not trace.get_current_span().get_span_context().is_valid
        assert baggage.get_baggage("protected") == MARKER
    finally:
        context.detach(token)


@pytest.mark.parametrize(
    "payload",
    [
        Payload(),
        Payload(metadata={"encoding": b"binary/plain"}, data=b"{}"),
        Payload(metadata={"encoding": b"json/plain", "extra": b"protected"}, data=b"{}"),
        Payload(metadata={"encoding": b"json/plain"}, data=b"\xff"),
        Payload(metadata={"encoding": b"json/plain"}, data=b"not-json"),
        Payload(metadata={"encoding": b"json/plain"}, data=b'{"x":NaN}'),
        Payload(metadata={"encoding": b"json/plain"}, data=b'{"x":1,"x":2}'),
        Payload(metadata={"encoding": b"json/plain"}, data=b"{" + b" " * 4096 + b"}"),
        header([PARENT]),
        header({"traceparent": [PARENT]}),
        header({"traceparent": PARENT, "x": [[[[[[[1]]]]]]]}),
        header({"traceparent": PARENT, "x": list(range(40))}),
    ],
    ids=[
        "empty",
        "encoding",
        "metadata",
        "utf8",
        "syntax",
        "nonfinite",
        "duplicate",
        "bytes",
        "not-object",
        "parent-type",
        "depth",
        "nodes",
    ],
)
def test_untrusted_trace_header_is_bounded_and_never_echoed(payload: Payload) -> None:
    root = GridCrewTracingInterceptor(NoOpTracer())
    before = payload.SerializeToString()
    token = context.attach(dirty_context())
    try:
        ctx = root._context_from_headers({HEADER: payload})
        assert ctx and not trace.get_current_span(ctx).get_span_context().is_valid
        assert not baggage.get_all(ctx)
        assert payload.SerializeToString() == before
    finally:
        context.detach(token)


def test_legacy_header_is_read_without_propagating_extra_fields_or_rewriting_original() -> None:
    root = GridCrewTracingInterceptor(NoOpTracer())
    original = {HEADER: header({"traceparent": PARENT, "baggage": MARKER, "tracestate": MARKER})}
    before = original[HEADER].SerializeToString()
    ctx = root._context_from_headers(original)
    token = context.attach(ctx)
    try:
        assert decoded(root._context_to_headers(original)) == {"traceparent": PARENT}
        assert original[HEADER].SerializeToString() == before
        assert root.payload_converter is not PayloadConverter.default
    finally:
        context.detach(token)


def test_no_active_span_removes_existing_reserved_header_without_touching_business() -> None:
    original = {HEADER: header({"baggage": MARKER}), "business": header({"revision": 3})}
    root = GridCrewTracingInterceptor(NoOpTracer())
    token = context.attach(dirty_context(with_span=False))
    try:
        assert root._context_to_headers(original) == {"business": original["business"]}
        assert HEADER in original
    finally:
        context.detach(token)


@pytest.mark.parametrize("with_span", [False, True])
async def test_actual_sdk_update_with_start_cleans_both_inputs(with_span: bool) -> None:
    class Capture(OutboundInterceptor):
        def __init__(self) -> None:
            pass

        async def start_update_with_start_workflow(
            self, input: StartWorkflowUpdateWithStartInput
        ) -> WorkflowUpdateHandle[Any]:
            for part in (input.start_workflow_input, input.update_workflow_input):
                assert "business" in part.headers
                if with_span:
                    assert decoded(part.headers) == {"traceparent": PARENT}
                else:
                    assert HEADER not in part.headers
            return cast(WorkflowUpdateHandle[Any], None)

    original = {HEADER: header({"baggage": MARKER}), "business": header("safe")}
    parts = [
        SimpleNamespace(headers=original, workflow="Synthetic", id="synthetic"),
        SimpleNamespace(headers=original, update_id="update"),
    ]
    request = cast(
        StartWorkflowUpdateWithStartInput,
        SimpleNamespace(start_workflow_input=parts[0], update_workflow_input=parts[1]),
    )
    token = context.attach(dirty_context(with_span=with_span))
    try:
        interceptor = GridCrewTracingInterceptor(NoOpTracer()).intercept_client(Capture())
        await interceptor.start_update_with_start_workflow(request)
        assert HEADER in original
    finally:
        context.detach(token)


def test_workflow_extension_registers_actual_sdk_extern_without_importing_host_runtime() -> None:
    root = GridCrewTracingInterceptor(NoOpTracer())
    request = WorkflowInterceptorClassInput(unsafe_extern_functions={})
    cls = root.workflow_interceptor_class(request)
    assert cls.__module__ == "gridcrew_temporal_workflows.tracing"
    assert request.unsafe_extern_functions == {
        "__temporal_opentelemetry_completed_span": root._completed_workflow_span
    }


def test_deterministic_facade_does_not_require_optional_opentelemetry_imports() -> None:
    script = """
import builtins
original = builtins.__import__
def isolated(name, *args, **kwargs):
    if name == 'opentelemetry' or name.startswith('opentelemetry.'):
        raise ModuleNotFoundError('optional telemetry is unavailable')
    return original(name, *args, **kwargs)
builtins.__import__ = isolated
import gridcrew_temporal_workflows
assert gridcrew_temporal_workflows.DigitalEmployeeTaskWorkflow
"""
    # Fixed interpreter and literal program; no shell or untrusted arguments.
    subprocess.run(  # noqa: S603
        [sys.executable, "-c", script], check=True, capture_output=True, timeout=15
    )
