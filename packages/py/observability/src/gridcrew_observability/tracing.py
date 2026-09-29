"""Bounded trace-only transport metadata; never authorization or execution state."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Literal
from uuid import UUID

from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.trace import Span, SpanKind, Status, StatusCode, Tracer
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

_PARENT = re.compile(r"00-([0-9a-f]{32})-([0-9a-f]{16})-(00|01)")
_PROPAGATOR = TraceContextTextMapPropagator()


def trace_parent_context(value: object, *, expected_trace_id: object = None) -> Context:
    """Invalid/legacy metadata makes a fresh root, without echoing its contents.

    M2 accepts only the bounded W3C version-00 traceparent. No baggage,
    tracestate, credentials or arbitrary headers cross a durable boundary.
    """
    if not isinstance(value, str):
        return Context()
    match = _PARENT.fullmatch(value)
    if (
        match is None
        or int(match[1], 16) == 0
        or int(match[2], 16) == 0
        or (expected_trace_id is not None and match[1] != expected_trace_id)
    ):
        return Context()
    return _PROPAGATOR.extract({"traceparent": value}, context=Context())


def current_trace_parent() -> str | None:
    context = trace.get_current_span().get_span_context()
    if not context.is_valid:
        return None
    return f"00-{context.trace_id:032x}-{context.span_id:016x}-{int(context.trace_flags) & 1:02x}"


@contextmanager
def transport_span(
    tracer: Tracer,
    *,
    kind: Literal["start", "update"],
    payload: Mapping[str, object],
    tenant_id: UUID,
    task_id: UUID,
    command_id: UUID,
    dispatch_id: UUID,
) -> Iterator[Span]:
    """Real finite delivery span, parented to the persisted actual API context."""
    context = trace_parent_context(
        payload.get("trace_parent"), expected_trace_id=payload.get("trace_id")
    )
    parent = trace.get_current_span(context).get_span_context()
    with tracer.start_as_current_span(
        f"gridcrew.temporal.dispatch.{kind}",
        context=context,
        kind=SpanKind.PRODUCER,
        attributes={
            "gridcrew.tenant_id": str(tenant_id),
            "gridcrew.task_id": str(task_id),
            "gridcrew.command_id": str(command_id),
            "gridcrew.dispatch_id": str(dispatch_id),
            "gridcrew.trace.context": "persisted" if parent.is_valid else "legacy_or_invalid",
        },
        record_exception=False,
        set_status_on_exception=False,
    ) as span:
        try:
            yield span
        except BaseException:
            # SDK/adapter errors may contain protected values. Preserve the
            # business exception but never serialize it into this span.
            span.set_status(Status(StatusCode.ERROR))
            span.set_attribute("gridcrew.dispatch.outcome", "failed_or_unknown")
            raise
