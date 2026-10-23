"""Telemetry boundary software proofs, not real GridCrew delivery evidence."""

from __future__ import annotations

import json
import logging
import weakref
from collections.abc import Sequence
from uuid import uuid4

import pytest
from gridcrew_observability.privacy import (
    PrivacyLogFormatter,
    PrivacySpanExporter,
    error_type,
    safe_attributes,
    safe_log_event,
    safe_process_exception,
    safe_span_name,
)
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import Link, SpanContext, SpanKind, StatusCode, TraceFlags, TraceState
from temporalio.contrib.opentelemetry import TracingInterceptor

MARKER = "s6-synthetic-fault-body-marker"


def test_uncaught_boundary_releases_finished_frame_locals_not_error_or_cause() -> None:
    class OwnedResource:
        pass

    resource = OwnedResource()
    reference = weakref.ref(resource)

    def fail(owned: OwnedResource) -> None:
        assert owned is reference()
        try:
            raise ValueError(MARKER)
        except ValueError as cause:
            raise RuntimeError(MARKER) from cause

    error: RuntimeError | None = None
    try:
        fail(resource)
    except RuntimeError as raised:
        error = raised
    assert error is not None and error.__cause__ is not None
    cause = error.__cause__
    del resource
    assert reference() is not None
    safe_process_exception(type(error), error, error.__traceback__)
    assert reference() is None
    assert error.__cause__ is cause
    assert str(error) == str(cause) == MARKER


def test_actual_locked_sdk_error_is_preserved_while_export_view_redacts_all_error_text() -> None:
    before = InMemorySpanExporter()
    after = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(before))
    provider.add_span_processor(SimpleSpanProcessor(PrivacySpanExporter(after)))
    tracer = provider.get_tracer("gridcrew")
    sdk = TracingInterceptor(tracer)
    task_id = str(uuid4())
    linked = SpanContext(1, 2, True, TraceFlags(1), TraceState([("protected", MARKER)]))
    original = RuntimeError(MARKER)
    try:
        with tracer.start_as_current_span(
            "gridcrew.temporal.dispatch.update", links=[Link(linked, {"body": MARKER})]
        ) as parent:
            with pytest.raises(RuntimeError) as raised:
                with sdk._start_as_current_span(
                    "QueryWorkflow:query",
                    attributes={"gridcrew.task_id": task_id, "body": MARKER},
                    kind=SpanKind.CLIENT,
                ):
                    raise original
            assert raised.value is original
        raw, safe = before.get_finished_spans()[0], after.get_finished_spans()[0]
        assert MARKER in str(raw.events[0].attributes) and MARKER in str(raw.status.description)
        assert MARKER not in safe.to_json()
        assert safe.status.status_code is raw.status.status_code is StatusCode.ERROR
        assert safe.status.description is None
        assert safe.events[0].attributes == {
            "exception.type": "RuntimeError",
            "exception.escaped": False,
        }
        assert safe.events[0].timestamp == raw.events[0].timestamp
        assert safe.get_span_context() == raw.get_span_context()
        assert safe.parent is not None and safe.parent.span_id == parent.get_span_context().span_id
        assert safe.name == raw.name == "QueryWorkflow:query"
        assert safe.start_time == raw.start_time and safe.end_time == raw.end_time
        assert safe.attributes == {"gridcrew.task_id": task_id}
        safe_parent = after.get_finished_spans()[1]
        assert safe_parent.links[0].context.trace_id == linked.trace_id
        assert safe_parent.links[0].context.span_id == linked.span_id
        assert not safe_parent.links[0].context.trace_state and not safe_parent.links[0].attributes
        assert MARKER in str(before.get_finished_spans()[1].links[0].attributes)
    finally:
        provider.shutdown()


@pytest.mark.parametrize("status", [SpanExportResult.SUCCESS, SpanExportResult.FAILURE])
def test_exporter_forwards_real_delivery_result_and_shutdown_flush(
    status: SpanExportResult,
) -> None:
    class Downstream(SpanExporter):
        stopped = False
        timeout = 0

        def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
            assert spans == ()
            return status

        def shutdown(self) -> None:
            self.stopped = True

        def force_flush(self, timeout_millis: int = 30_000) -> bool:
            self.timeout = timeout_millis
            return False

    downstream = Downstream()
    wrapper = PrivacySpanExporter(downstream)
    assert wrapper.export(()) is status
    assert not wrapper.force_flush(123) and downstream.timeout == 123
    wrapper.shutdown()
    assert downstream.stopped


def test_standard_dependency_log_does_not_format_original_exception_args_or_extra() -> None:
    class ProtectedArgument:
        def __str__(self) -> str:
            raise AssertionError("Raw log argument must never be formatted")

    error = RuntimeError(MARKER)
    record = logging.LogRecord(
        "temporalio.activity",
        logging.WARNING,
        "protected-local-path",
        42,
        "Completing activity as failed",
        (ProtectedArgument(),),
        (type(error), error, None),
    )
    record.stack_info = MARKER
    details = {
        "workflow_id": "gc-task-v1-" + uuid4().hex,
        "run_id": str(uuid4()),
        "body": MARKER,
    }
    record.temporal_activity = details
    original_args = record.args
    result = json.loads(PrivacyLogFormatter().format(record))
    assert MARKER not in json.dumps(result)
    assert result["event"] == "temporal_activity_failed"
    assert result["error_type"] == "RuntimeError" and result["exception_observed"]
    assert result["temporalRunID"] == details["run_id"]
    assert (
        record.args is original_args and record.exc_info is not None and record.stack_info == MARKER
    )


def test_unknown_log_message_and_exception_type_cannot_become_a_privacy_escape() -> None:
    record = logging.LogRecord(MARKER, logging.ERROR, MARKER, 1, MARKER, (), None)
    record.error_type = MARKER
    result = json.loads(PrivacyLogFormatter().format(record))
    assert MARKER not in json.dumps(result)
    assert result["event"] == "dependency_log" and result["error_type"] == "unclassified_error"
    assert safe_log_event(
        {"event": MARKER, "body": MARKER, "exception": MARKER, "stack": MARKER}
    ) == {"event": "application_log"}


def test_sdk_wrapped_activity_log_uses_its_fixed_error_identifier_not_raw_message() -> None:
    error = RuntimeError(MARKER)
    record = logging.LogRecord(
        "temporalio.activity", logging.WARNING, "", 1, MARKER, (), (type(error), error, None)
    )
    setattr(record, "__temporal_error_identifier", "ActivityFailure")
    result = json.loads(PrivacyLogFormatter().format(record))
    assert result["event"] == "temporal_activity_failed" and result["error_type"] == "RuntimeError"
    assert MARKER not in json.dumps(result)


def test_structured_application_exception_retains_safe_event_and_typed_references() -> None:
    task_id = str(uuid4())
    error = ValueError(MARKER)
    result = safe_log_event(
        {
            "event": "unhandled_api_error",
            "task_id": task_id,
            "correlation_id": MARKER,
            "exc_info": (type(error), error, None),
            "exception": MARKER,
            "level": "error",
            "body": MARKER,
        }
    )
    assert result == {
        "event": "unhandled_api_error",
        "task_id": task_id,
        "level": "error",
        "error_type": "ValueError",
        "exception_observed": True,
    }
    assert MARKER not in json.dumps(result)


def test_unknown_fields_and_unsafe_numeric_or_sequence_values_fail_closed() -> None:
    assert (
        safe_attributes(
            {
                "exception.message": MARKER,
                "baggage": MARKER,
                "credential": MARKER,
                "http.method": [MARKER],
                "http.route": "/api?nonce=" + MARKER,
                "gridcrew.activity.attempt": float("nan"),
                "duration_ms": 10**1000,
                "temporalRunID": MARKER,
            }
        )
        == {}
    )
    assert safe_log_event({"event": [MARKER], "level": [MARKER]}) == {"event": "application_log"}


@pytest.mark.parametrize("name", [MARKER, "StartWorkflow:" + MARKER, "POST /api?nonce=" + MARKER])
def test_unapproved_span_operation_name_is_not_exported(name: str) -> None:
    assert MARKER not in safe_span_name(name)


@pytest.mark.parametrize(
    "name",
    [
        "RunWorkflow:DigitalEmployeeTaskWorkflow",
        "RunActivity:gridcrew.execution.artifact.commit_approved.v1",
        "gridcrew.activity.task.register_run",
        "POST /api/v1/tasks/{task_id}",
    ],
)
def test_registered_body_free_span_names_are_preserved(name: str) -> None:
    assert safe_span_name(name) == name


def test_qualified_sdk_error_type_is_normalized_without_inventing_an_error_reason() -> None:
    assert error_type("temporalio.exceptions.ActivityError") == "ActivityError"
    assert error_type("BrokenThreadPool") == "BrokenThreadPool"
    assert error_type("concurrent.futures.thread.BrokenThreadPool") == "unclassified_error"
    assert error_type("untrusted." + MARKER) == "unclassified_error"


@pytest.mark.parametrize("route", ["/" + MARKER, "/api/v1/tasks/" + MARKER, "/api/v1/" + MARKER])
def test_path_shaped_body_is_not_a_registered_route_or_span_operation(route: str) -> None:
    assert safe_attributes({"http.route": route}) == {}
    assert safe_span_name("GET " + route) == "observation"


@pytest.mark.parametrize("route", ["/api/v1/tasks", "/api/v1/tasks/{task_id}", "unmatched"])
def test_actual_registered_http_templates_and_unmatched_are_preserved(route: str) -> None:
    assert safe_attributes({"http.route": route}) == {"http.route": route}
    assert safe_span_name("GET " + route) == "GET " + route


def test_custom_log_level_name_is_not_an_arbitrary_metadata_carrier() -> None:
    record = logging.LogRecord("uvicorn.error", 35, "unused", 1, MARKER, (), None)
    record.levelname = MARKER
    result = json.loads(PrivacyLogFormatter().format(record))
    assert result["source"] == "uvicorn" and result["level"] == "unknown"
    assert MARKER not in json.dumps(result)
