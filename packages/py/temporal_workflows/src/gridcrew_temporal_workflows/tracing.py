"""Opt-in SDK tracing boundary for hosts that already install OpenTelemetry.

Only a canonical traceparent may enter Temporal's reserved tracing payload.
This module is deliberately not imported by the deterministic package facade.
Business payloads, other application headers and the SDK's span/replay behavior
are unchanged. A trace identifier never grants authorization.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any, Protocol

from gridcrew_contracts.json_values import JsonShapeError, decode_json
from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.propagators.textmap import (
    CarrierT,
    CarrierValT,
    Getter,
    Setter,
    TextMapPropagator,
    default_getter,
    default_setter,
)
from opentelemetry.trace import NonRecordingSpan, SpanContext, SpanKind, TraceFlags
from opentelemetry.util.types import Attributes
from temporalio.api.common.v1 import Payload
from temporalio.client import (
    OutboundInterceptor,
    StartWorkflowUpdateWithStartInput,
    WorkflowUpdateHandle,
)
from temporalio.contrib.opentelemetry import (
    TracingInterceptor,
    TracingWorkflowInboundInterceptor,
)
from temporalio.converter import PayloadConverter
from temporalio.worker import WorkflowInboundInterceptor, WorkflowInterceptorClassInput

_PARENT = re.compile(r"00-([0-9a-f]{32})-([0-9a-f]{16})-(00|01)")
_HEADER = "_tracer-data"
_MAX_HEADER_BYTES = 4096
# The SDK attaches a supplied activity context only when it is truthy. This
# fixed private entry ensures even a missing/invalid header replaces ambient
# context rather than inheriting baggage. It is never injected or exported.
_ROOT_CONTEXT_KEY = "__gridcrew_temporal_trace_boundary__"
type _Carrier = dict[str, CarrierValT]


def _parent(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    match = _PARENT.fullmatch(value)
    if match is None or int(match[1], 16) == 0 or int(match[2], 16) == 0:
        return None
    return value


def _carrier(value: object) -> _Carrier:
    if not isinstance(value, dict):
        return {}
    parent = _parent(value.get("traceparent"))
    return {"traceparent": parent} if parent is not None else {}


class TraceOnlyPropagator(TextMapPropagator):
    """No baggage, tracestate or ambient context crosses a durable boundary."""

    def extract(
        self,
        carrier: CarrierT,
        context: Context | None = None,
        getter: Getter[CarrierT] = default_getter,
    ) -> Context:
        fresh = Context({_ROOT_CONTEXT_KEY: True})
        values = getter.get(carrier, "traceparent")
        parent = _parent(values[0]) if values is not None and len(values) == 1 else None
        if parent is None:
            return fresh
        span = SpanContext(
            trace_id=int(parent[3:35], 16),
            span_id=int(parent[36:52], 16),
            is_remote=True,
            trace_flags=TraceFlags(int(parent[53:55], 16)),
        )
        return trace.set_span_in_context(NonRecordingSpan(span), fresh)

    def inject(
        self,
        carrier: CarrierT,
        context: Context | None = None,
        setter: Setter[CarrierT] = default_setter,
    ) -> None:
        span = trace.get_current_span(context).get_span_context()
        if span.is_valid:
            setter.set(
                carrier,
                "traceparent",
                f"00-{span.trace_id:032x}-{span.span_id:016x}-{int(span.trace_flags) & 1:02x}",
            )

    @property
    def fields(self) -> set[str]:
        return {"traceparent"}


class _TracePayloadConverter(PayloadConverter):
    """Bound only the reserved SDK header; never convert business payloads."""

    def to_payloads(self, values: Sequence[Any]) -> list[Payload]:
        return PayloadConverter.default.to_payloads([_carrier(value) for value in values])

    def from_payloads(
        self, payloads: Sequence[Payload], type_hints: list[type] | None = None
    ) -> list[Any]:
        result: list[_Carrier] = []
        for payload in payloads:
            if (
                len(payload.data) > _MAX_HEADER_BYTES
                or len(payload.metadata) != 1
                or payload.metadata.get("encoding") != b"json/plain"
            ):
                result.append({})
                continue
            try:
                value = decode_json(
                    payload.data, max_bytes=_MAX_HEADER_BYTES, max_depth=4, max_nodes=32
                )
            except JsonShapeError:
                result.append({})
                continue
            result.append(_carrier(value))
        return result


_PROPAGATOR = TraceOnlyPropagator()
_CONVERTER = _TracePayloadConverter()


def _headers(headers: Mapping[str, Payload], carrier: _Carrier) -> Mapping[str, Payload]:
    cleaned = {key: value for key, value in headers.items() if key != _HEADER}
    safe = _carrier(carrier)
    if safe:
        cleaned[_HEADER] = _CONVERTER.to_payloads([safe])[0]
    return cleaned


class _UpdateWithStartHeaders(OutboundInterceptor):
    async def start_update_with_start_workflow(
        self, input: StartWorkflowUpdateWithStartInput
    ) -> WorkflowUpdateHandle[Any]:
        # SDK copies the start header only when a span exists. With a no-op
        # tracer it would otherwise retain a caller-supplied update header.
        parent = input.start_workflow_input.headers.get(_HEADER)
        carrier = _CONVERTER.from_payloads([parent])[0] if parent is not None else {}
        input.update_workflow_input.headers = _headers(input.update_workflow_input.headers, carrier)
        return await super().start_update_with_start_workflow(input)


class GridCrewTracingInterceptor(TracingInterceptor):
    """SDK-supported client/worker extension with one bounded trace header."""

    def __init__(
        self, tracer: trace.Tracer | None = None, *, always_create_workflow_spans: bool = False
    ) -> None:
        super().__init__(tracer, always_create_workflow_spans=always_create_workflow_spans)
        self.text_map_propagator = _PROPAGATOR
        self.payload_converter = _CONVERTER

    def intercept_client(self, next: OutboundInterceptor) -> OutboundInterceptor:
        return super().intercept_client(_UpdateWithStartHeaders(next))

    def workflow_interceptor_class(
        self, input: WorkflowInterceptorClassInput
    ) -> type[TracingWorkflowInboundInterceptor]:
        super().workflow_interceptor_class(input)
        return _TraceOnlyWorkflowInbound

    def _context_to_headers(self, headers: Mapping[str, Payload]) -> Mapping[str, Payload]:
        carrier: _Carrier = {}
        self.text_map_propagator.inject(carrier)
        return _headers(headers, carrier)

    def _context_from_headers(self, headers: Mapping[str, Payload]) -> Context:
        payload = headers.get(self.header_key)
        carrier = _CONVERTER.from_payloads([payload])[0] if payload is not None else {}
        return self.text_map_propagator.extract(carrier)


class _InputWithHeaders(Protocol):
    headers: Mapping[str, Payload]


class _InputWithStringHeaders(Protocol):
    headers: Mapping[str, str] | None


class _TraceOnlyWorkflowInbound(TracingWorkflowInboundInterceptor):
    def __init__(self, next: WorkflowInboundInterceptor) -> None:
        super().__init__(next)
        self.text_map_propagator = _PROPAGATOR
        self.payload_converter = _CONVERTER

    def _context_carrier_to_headers(
        self, carrier: _Carrier, headers: Mapping[str, Payload]
    ) -> Mapping[str, Payload]:
        return _headers(headers, carrier)

    def _completed_span(
        self,
        span_name: str,
        *,
        link_context_carrier: _Carrier | None = None,
        add_to_outbound: _InputWithHeaders | None = None,
        add_to_outbound_str: _InputWithStringHeaders | None = None,
        new_span_even_on_replay: bool = False,
        additional_attributes: Attributes = None,
        exception: Exception | None = None,
        kind: SpanKind = SpanKind.INTERNAL,
    ) -> None:
        # Clear untrusted reserved headers even when SDK emits no span (no
        # parent/no-op tracer/replay). Keep every business header untouched.
        if add_to_outbound is not None:
            add_to_outbound.headers = _headers(add_to_outbound.headers, {})
        super()._completed_span(
            span_name,
            link_context_carrier=link_context_carrier,
            add_to_outbound=add_to_outbound,
            add_to_outbound_str=add_to_outbound_str,
            new_span_even_on_replay=new_span_even_on_replay,
            additional_attributes=additional_attributes,
            exception=exception,
            kind=kind,
        )
