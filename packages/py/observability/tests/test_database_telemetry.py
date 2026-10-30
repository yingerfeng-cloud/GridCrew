"""Actual current-span aggregation and safe export; no DB, worker, or exporter traffic."""

import asyncio
import gc
import weakref
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from gridcrew_observability.database import observe_sql_execution
from gridcrew_observability.privacy import PrivacySpanExporter
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
from opentelemetry.sdk.trace import Span, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import Tracer


@pytest.fixture
def telemetry() -> Iterator[tuple[Tracer, InMemorySpanExporter, InMemorySpanExporter]]:
    raw, safe = InMemorySpanExporter(), InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(raw))
    provider.add_span_processor(SimpleSpanProcessor(PrivacySpanExporter(safe)))
    try:
        yield provider.get_tracer("gridcrew"), raw, safe
    finally:
        provider.shutdown()


def test_current_span_gets_four_aggregates_and_no_sql_values_on_wire(
    telemetry: tuple[Tracer, InMemorySpanExporter, InMemorySpanExporter],
) -> None:
    tracer, raw, safe = telemetry
    marker = "synthetic-private-sql-value-canary"
    with tracer.start_as_current_span(
        "gridcrew.activity.task.capability",
        attributes={"db.statement": marker, "db.parameters": marker},
    ):
        observe_sql_execution(0.005, False)
        observe_sql_execution(0.008, True)
    expected = {
        "gridcrew.sql.count": 2,
        "gridcrew.sql.duration_ms": 13.0,
        "gridcrew.sql.max_duration_ms": 8.0,
        "gridcrew.sql.failures": 1,
    }
    assert safe.get_finished_spans()[0].attributes == expected
    wire = encode_spans(safe.get_finished_spans()).SerializeToString()
    assert marker.encode() not in wire and b"db.statement" not in wire
    assert marker in raw.get_finished_spans()[0].to_json()
    assert len(raw.get_finished_spans()) == len(safe.get_finished_spans()) == 1


def test_nested_spans_count_only_sql_completed_in_the_current_span(
    telemetry: tuple[Tracer, InMemorySpanExporter, InMemorySpanExporter],
) -> None:
    tracer, raw, _ = telemetry
    with tracer.start_as_current_span("parent"):
        observe_sql_execution(0.001, False)
        with tracer.start_as_current_span("child"):
            observe_sql_execution(0.003, True)
        observe_sql_execution(0.002, False)
    spans = {span.name: span for span in raw.get_finished_spans()}
    assert spans["parent"].attributes == {
        "gridcrew.sql.count": 2,
        "gridcrew.sql.duration_ms": 3.0,
        "gridcrew.sql.max_duration_ms": 2.0,
        "gridcrew.sql.failures": 0,
    }
    assert spans["child"].attributes == {
        "gridcrew.sql.count": 1,
        "gridcrew.sql.duration_ms": 3.0,
        "gridcrew.sql.max_duration_ms": 3.0,
        "gridcrew.sql.failures": 1,
    }


async def test_concurrent_tasks_have_separate_current_span_aggregates(
    telemetry: tuple[Tracer, InMemorySpanExporter, InMemorySpanExporter],
) -> None:
    tracer, raw, _ = telemetry

    async def task(number: int) -> None:
        with tracer.start_as_current_span(str(number)):
            for _ in range(number):
                observe_sql_execution(0.001, False)
                await asyncio.sleep(0)

    await asyncio.gather(*(task(number) for number in range(1, 9)))
    assert len(raw.get_finished_spans()) == 8
    for span in raw.get_finished_spans():
        assert span.attributes is not None
        assert span.attributes["gridcrew.sql.count"] == int(span.name)
        assert span.attributes["gridcrew.sql.duration_ms"] == float(span.name)


def test_shared_span_updates_are_atomic_across_threads(
    telemetry: tuple[Tracer, InMemorySpanExporter, InMemorySpanExporter],
) -> None:
    tracer, raw, _ = telemetry
    with tracer.start_as_current_span("shared") as span:

        def update(_: int) -> None:
            with trace.use_span(span, end_on_exit=False):
                observe_sql_execution(0.001, False)

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(update, range(200)))
    assert raw.get_finished_spans()[0].attributes == {
        "gridcrew.sql.count": 200,
        "gridcrew.sql.duration_ms": 200.0,
        "gridcrew.sql.max_duration_ms": 1.0,
        "gridcrew.sql.failures": 0,
    }


@pytest.mark.parametrize("duration", [float("nan"), float("inf"), -1, True, "private"])
@pytest.mark.parametrize("failed", [False, "private"])
def test_invalid_observation_values_are_not_exported(
    telemetry: tuple[Tracer, InMemorySpanExporter, InMemorySpanExporter],
    duration: Any,
    failed: Any,
) -> None:
    tracer, raw, _ = telemetry
    with tracer.start_as_current_span("invalid"):
        observe_sql_execution(duration, failed)
    assert not raw.get_finished_spans()[0].attributes


def test_no_span_and_ended_span_are_ignored_without_retaining_span_state(
    telemetry: tuple[Tracer, InMemorySpanExporter, InMemorySpanExporter],
) -> None:
    tracer, raw, _ = telemetry
    observe_sql_execution(0.001, False)
    span = tracer.start_span("ended")
    reference = weakref.ref(span)
    span.end()
    with trace.use_span(span, end_on_exit=False):
        observe_sql_execution(0.001, True)
    assert not raw.get_finished_spans()[0].attributes
    del span
    gc.collect()
    assert reference() is None
    assert len(raw.get_finished_spans()) == 1


@pytest.mark.parametrize("failure", [RuntimeError("private"), asyncio.CancelledError()])
def test_span_adapter_failure_cannot_replace_the_business_outcome(
    telemetry: tuple[Tracer, InMemorySpanExporter, InMemorySpanExporter],
    monkeypatch: pytest.MonkeyPatch,
    failure: BaseException,
) -> None:
    tracer, _, _ = telemetry
    with tracer.start_as_current_span("adapter") as span:

        def unavailable(*_: object, **__: object) -> None:
            raise failure

        assert isinstance(span, Span)
        monkeypatch.setattr(span, "set_attributes", unavailable)
        observe_sql_execution(0.001, False)
        assert trace.get_current_span() is span


def test_real_sqlite_events_feed_current_span_without_statement_or_parameter_capture(
    telemetry: tuple[Tracer, InMemorySpanExporter, InMemorySpanExporter],
) -> None:
    from gridcrew_persistence.database import _install_sql_observer
    from sqlalchemy import create_engine, text
    from sqlalchemy.exc import DBAPIError

    tracer, _, safe = telemetry
    marker = "sql-private-wire-canary"
    engine = create_engine("sqlite://")
    _install_sql_observer(engine, observe_sql_execution)
    try:
        with tracer.start_as_current_span("gridcrew.activity.task.capability"):
            with engine.connect() as connection:
                assert (
                    connection.scalar(
                        text("SELECT :value /* sql-private-wire-canary */"),
                        {"value": marker},
                    )
                    == marker
                )
                with pytest.raises(DBAPIError):
                    connection.execute(text("SELECT * FROM absent /* sql-private-wire-canary */"))
        span = safe.get_finished_spans()[0]
        assert span.attributes is not None
        assert span.attributes["gridcrew.sql.count"] == 2
        assert span.attributes["gridcrew.sql.failures"] == 1
        assert isinstance(span.attributes["gridcrew.sql.duration_ms"], float)
        assert isinstance(span.attributes["gridcrew.sql.max_duration_ms"], float)
        assert (
            span.attributes["gridcrew.sql.duration_ms"]
            >= span.attributes["gridcrew.sql.max_duration_ms"]
            >= 0
        )
        assert marker.encode() not in encode_spans((span,)).SerializeToString()
    finally:
        engine.dispose()
