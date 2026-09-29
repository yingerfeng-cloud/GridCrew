from __future__ import annotations

from uuid import uuid4

import pytest
from gridcrew_observability.tracing import (
    current_trace_parent,
    trace_parent_context,
    transport_span,
)
from opentelemetry import baggage, trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode


@pytest.mark.parametrize(
    "value",
    [
        None,
        1,
        "",
        "secret-marker",
        "00-" + "0" * 32 + "-" + "1" * 16 + "-01",
        "00-" + "1" * 32 + "-" + "0" * 16 + "-01",
        "00-" + "1" * 32 + "-" + "2" * 16 + "-ff",
        "01-" + "1" * 32 + "-" + "2" * 16 + "-01",
        "00-" + "A" * 32 + "-" + "2" * 16 + "-01",
        "00-" + "1" * 32 + "-" + "2" * 16 + "-01\n",
        "00-" + "1" * 32 + "-" + "2" * 16 + "-01-extra",
    ],
)
def test_invalid_context_is_empty_and_does_not_borrow_ambient_span(value: object) -> None:
    provider = TracerProvider()
    with provider.get_tracer("test").start_as_current_span("ambient"):
        context = trace_parent_context(value)
        assert not trace.get_current_span(context).get_span_context().is_valid
        assert baggage.get_all(context) == {}
    provider.shutdown()


def test_real_finite_api_parent_is_preserved_without_baggage_or_raw_payload() -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("test")
    tenant, task, command, dispatch = (uuid4() for _ in range(4))
    with tracer.start_as_current_span("POST HTTP request") as parent:
        trace_id = f"{parent.get_span_context().trace_id:032x}"
        trace_parent = current_trace_parent()
    assert trace_parent is not None
    with tracer.start_as_current_span("another task"):
        with transport_span(
            tracer,
            kind="start",
            payload={
                "trace_parent": trace_parent,
                "trace_id": trace_id,
                "values": {"credential": "sensitive-test-marker"},
                "baggage": "sensitive-test-marker",
            },
            tenant_id=tenant,
            task_id=task,
            command_id=command,
            dispatch_id=dispatch,
        ) as span:
            assert span.get_span_context().trace_id == parent.get_span_context().trace_id
            assert baggage.get_all() == {}
    delivered = next(item for item in exporter.get_finished_spans() if "dispatch" in item.name)
    assert delivered.parent is not None
    assert delivered.parent.trace_id == parent.get_span_context().trace_id
    assert delivered.parent.span_id == parent.get_span_context().span_id
    assert delivered.parent.is_remote
    assert delivered.start_time is not None
    assert delivered.end_time is not None and delivered.end_time >= delivered.start_time
    assert "sensitive-test-marker" not in str(delivered.attributes)
    assert delivered.attributes is not None
    assert delivered.attributes["gridcrew.task_id"] == str(task)
    assert not trace.get_current_span().get_span_context().is_valid
    provider.shutdown()


def test_mismatched_trace_id_cannot_construct_a_parent() -> None:
    context = trace_parent_context(
        "00-" + "1" * 32 + "-" + "2" * 16 + "-01", expected_trace_id="3" * 32
    )
    assert not trace.get_current_span(context).get_span_context().is_valid


def test_delivery_exception_is_preserved_but_its_message_is_not_exported() -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    error = TimeoutError("sensitive-test-marker")
    with pytest.raises(TimeoutError) as raised:
        with transport_span(
            provider.get_tracer("test"),
            kind="update",
            payload={},
            tenant_id=uuid4(),
            task_id=uuid4(),
            command_id=uuid4(),
            dispatch_id=uuid4(),
        ):
            raise error
    assert raised.value is error
    span = exporter.get_finished_spans()[0]
    assert span.status.status_code is StatusCode.ERROR
    assert span.status.description is None
    assert span.events == ()
    assert "sensitive-test-marker" not in str(span.attributes)
    provider.shutdown()
