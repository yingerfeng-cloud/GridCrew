"""Private software ports only: no gRPC channel, socket, process or provider request."""

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import grpc  # type: ignore[import-untyped]
import pytest
from google.protobuf.message import DecodeError
from gridcrew_observability import privacy_otlp as m
from opentelemetry.exporter.otlp.proto.grpc import exporter as sdk
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import (
    ExportMetricsPartialSuccess,
    ExportMetricsServiceRequest,
    ExportMetricsServiceResponse,
)
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTracePartialSuccess,
    ExportTraceServiceRequest,
    ExportTraceServiceResponse,
)
from opentelemetry.proto.metrics.v1.metrics_pb2 import ResourceMetrics
from opentelemetry.proto.trace.v1.trace_pb2 import ResourceSpans
from opentelemetry.sdk.metrics.export import MetricsData
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult


class Wire:
    def __init__(self) -> None:
        self.calls: list[tuple[bytes, dict[str, Any]]] = []
        self.response = b""
        self.failure: BaseException | None = None
        self.bad_ack = False

    def with_call(self, raw: bytes, **kwargs: Any) -> tuple[bytes, Any]:
        self.calls.append((raw, kwargs))
        if self.failure is not None:
            raise self.failure
        headers = dict(kwargs["metadata"])
        ack = [
            (k, v) for k, v in headers.items() if k.startswith(m._PREFIX) and k != m._PREFIX + "run"
        ]
        if self.bad_ack:
            ack = []
        return self.response, SimpleNamespace(trailing_metadata=lambda: ack)


def fixture() -> tuple[Any, list[Any], Wire, Any]:
    events: list[Any] = []
    ledger = m.OtlpWindowLedger(
        str(uuid4()),
        str(uuid4()),
        lambda stage, row, raw: events.append((stage, row, raw)),
        enabled=True,
    )
    ledger.open_window(str(uuid4()), "1" * 64, "2" * 64)
    wire = Wire()
    return ledger, events, wire, m.AuditedExportClient(wire, ledger, "traces")


def receiver(ledger: Any) -> dict[str, Any]:
    return {
        **ledger.window,
        "closing_sequence": ledger.sequence,
        "closing_bytes": ledger.total_bytes,
        "requests": [
            {k: row[k] for k in ("sequence", "kind", "request_bytes", "request_sha256")}
            for row in ledger.attempts
        ],
        "failed_requests": 0,
        "rejected_requests": 0,
        "receiver_drained": True,
    }


def request() -> ExportTraceServiceRequest:
    return ExportTraceServiceRequest(resource_spans=[ResourceSpans()])


def test_trace_and_metric_calls_cannot_reorder_physical_sequence() -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    ledger, _, wire, trace_client = fixture()
    entered, release = Event(), Event()
    original = wire.with_call

    def first(raw: bytes, **kwargs: Any) -> tuple[bytes, Any]:
        entered.set()
        assert release.wait(3)
        return original(raw, **kwargs)

    wire.with_call = first  # type: ignore[method-assign]
    metric_wire = Wire()
    metric_client = m.AuditedExportClient(metric_wire, ledger, "metrics")
    with ThreadPoolExecutor(max_workers=2) as pool:
        trace = pool.submit(trace_client.Export, request())
        assert entered.wait(3)
        metric = pool.submit(
            metric_client.Export, ExportMetricsServiceRequest(resource_metrics=[ResourceMetrics()])
        )
        # While the first physical call is in progress, no second intent or RPC
        # can overtake it. Releasing it allows both actual transport calls.
        assert ledger.sequence == 1 and not metric_wire.calls
        release.set()
        trace.result(timeout=3)
        metric.result(timeout=3)
    assert [row["kind"] for row in ledger.attempts] == ["traces", "metrics"]
    assert [row["sequence"] for row in ledger.attempts] == [1, 2]
    assert not ledger.gaps


def test_disabled_before_sink_or_external_operations() -> None:
    with pytest.raises(ValueError, match="disabled"):
        m.OtlpWindowLedger("invalid", "invalid", lambda *_: pytest.fail("sink"))


def test_raw_bytes_intent_precedes_one_physical_call_and_ack_is_bound() -> None:
    ledger, events, wire, client = fixture()
    original = wire.with_call

    def send(raw: bytes, **kwargs: Any) -> tuple[bytes, Any]:
        assert events[-1][0] == "request" and events[-1][2] == raw
        return original(raw, **kwargs)

    wire.with_call = send  # type: ignore[method-assign]
    assert client.Export(request(), timeout=1) == ExportTraceServiceResponse()
    assert wire.calls[0][0] == request().SerializeToString()
    assert ledger.attempts[0]["receiver_ack_matches"]
    assert events[-1][0] == "response" and events[-1][2] == b""
    assert ledger.inflight == 0


@pytest.mark.parametrize("damage", ["partial", "ack", "invalid", "error"])
def test_every_nonexact_physical_response_retains_a_gap(damage: str) -> None:
    ledger, events, wire, client = fixture()
    if damage == "partial":
        wire.response = ExportTraceServiceResponse(
            partial_success=ExportTracePartialSuccess(rejected_spans=1, error_message="synthetic")
        ).SerializeToString()
    elif damage == "ack":
        wire.bad_ack = True
    elif damage == "invalid":
        wire.response = b"invalid protobuf"
    else:
        wire.failure = RuntimeError("synthetic error must not be archived")
    if damage in {"invalid", "error"}:
        with pytest.raises((DecodeError, RuntimeError)):
            client.Export(request())
    else:
        client.Export(request())
    assert ledger.gaps and ledger.inflight == 0
    if damage == "invalid":
        assert any(
            stage == "physical_response" and raw == wire.response for stage, _, raw in events
        )
    assert "synthetic error must not be archived" not in repr(events)


def test_sink_failure_before_send_never_calls_transport() -> None:
    ledger, _, wire, client = fixture()

    def broken(stage: str, row: Any, raw: bytes) -> None:
        if stage == "request":
            raise OSError("synthetic sink")

    ledger.sink = broken
    with pytest.raises(OSError):
        client.Export(request())
    assert not wire.calls and ledger.inflight == 0 and "audit_sink_failed" in ledger.gaps


def test_bound_fails_before_call_and_afterclose_cannot_send(monkeypatch: Any) -> None:
    ledger, _, wire, client = fixture()
    monkeypatch.setattr(m, "MAX_ATTEMPTS", 1)
    client.Export(request())
    with pytest.raises(ValueError, match="bounded"):
        client.Export(request())
    closed = ledger.close_window()
    assert not closed["transport_consistent"] and not closed["scope_completeness_claimed"]
    with pytest.raises(ValueError, match="open Run"):
        client.Export(request())
    assert len(wire.calls) == 1


def test_sync_processor_no_queue_sanitizes_and_supports_distinct_Run_windows() -> None:
    ledger, _, wire, client = fixture()

    class Exporter(SpanExporter):
        def export(self, spans: Any) -> SpanExportResult:
            from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans

            client.Export(encode_spans(spans))
            return SpanExportResult.SUCCESS

        def force_flush(self, timeout_millis: int = 30000) -> bool:
            return True

        def shutdown(self) -> None:
            pass

    provider = m.local_trace_provider(Exporter(), ledger)
    tracer = provider.get_tracer("gridcrew")
    try:
        with tracer.start_as_current_span(
            "gridcrew.model.exchange", attributes={"secret": "hidden"}
        ):
            pass
        assert len(wire.calls) == 1 and b"hidden" not in wire.calls[0][0]
        assert provider.force_flush()
        closing = ledger.close_window(receiver(ledger))
        assert closing["transport_consistent"] and not closing["scope_completeness_claimed"]
        assert closing["independent_requirements"]
        prior_sequence = ledger.sequence
        ledger.open_window(str(uuid4()), "1" * 64, "2" * 64)
        with tracer.start_as_current_span("gridcrew.model.exchange"):
            pass
        assert provider.force_flush()
        assert ledger.sequence == prior_sequence + 1
        assert ledger.close_window(receiver(ledger))["transport_consistent"]
    finally:
        provider.shutdown()


def test_open_span_or_failed_flush_prevents_transport_consistency() -> None:
    ledger, _, _, _ = fixture()

    class Exporter(SpanExporter):
        def export(self, spans: Any) -> SpanExportResult:
            return SpanExportResult.SUCCESS

        def force_flush(self, timeout_millis: int = 30000) -> bool:
            return False

    exporter = Exporter()
    processor = m.SynchronousAuditSpanProcessor(exporter, ledger)
    processor.active.add(1)
    assert not processor.force_flush()
    result = ledger.close_window(receiver(ledger))
    assert "trace_recording_incomplete" in result["gaps"]
    assert "trace_processor_not_drained" in result["gaps"]


class Retry(grpc.RpcError):  # type: ignore[misc]
    def code(self) -> grpc.StatusCode:
        return grpc.StatusCode.UNAVAILABLE

    def trailing_metadata(self) -> tuple[()]:
        return ()

    def details(self) -> str:
        return "synthetic retry"


@pytest.mark.parametrize("kind", ["traces", "metrics"])
def test_locked_SDK_retry_and_channel_reinitialization_are_each_audited(
    monkeypatch: Any, kind: str
) -> None:
    ledger, _, _, _ = fixture()

    class Channel:
        def __init__(self, wire: Wire) -> None:
            self.wire = wire

        def unary_unary(self, *args: Any, **kwargs: Any) -> Wire:
            return self.wire

        def close(self) -> None:
            pass

    channels: list[Channel] = []

    def channel(*args: Any, **kwargs: Any) -> Channel:
        assert ("grpc.enable_retries", 0) in kwargs["options"]
        assert ("grpc.enable_http_proxy", 0) in kwargs["options"]
        wire = Wire()
        if not channels:
            wire.failure = Retry()
        result = Channel(wire)
        channels.append(result)
        return result

    monkeypatch.setattr(sdk, "insecure_channel", channel)
    cls = m.AuditedOTLPSpanExporter if kind == "traces" else m.AuditedOTLPMetricExporter
    exporter = cls(ledger, endpoint="http://127.0.0.1:12345", token="a" * 64)
    monkeypatch.setattr(exporter._shutdown_in_progress, "wait", lambda _: False)
    query = (
        request()
        if kind == "traces"
        else ExportMetricsServiceRequest(resource_metrics=[ResourceMetrics()])
    )
    monkeypatch.setattr(exporter, "_translate_data", lambda _: query)
    monkeypatch.setattr(exporter, "_count_data", lambda _: 1)
    try:
        if isinstance(exporter, m.AuditedOTLPSpanExporter):
            assert exporter._export(()) is exporter._result.SUCCESS
        else:
            assert exporter._export(MetricsData(())) is exporter._result.SUCCESS
        assert len(channels) == len(ledger.attempts) == 2
        assert [r["outcome"] for r in ledger.attempts] == ["rpc_error", "response"]
        assert ledger.attempts[1]["receiver_ack_matches"]
        assert ledger.attempts[0]["request_sha256"] == ledger.attempts[1]["request_sha256"]
    finally:
        exporter.shutdown()


def test_metric_partial_response_is_not_a_success_claim() -> None:
    ledger, _, wire, _ = fixture()
    wire.response = ExportMetricsServiceResponse(
        partial_success=ExportMetricsPartialSuccess(rejected_data_points=2)
    ).SerializeToString()
    client = m.AuditedExportClient(wire, ledger, "metrics")
    client.Export(ExportMetricsServiceRequest(resource_metrics=[ResourceMetrics()]))
    assert "partial_success" in ledger.gaps


def test_missing_receiver_or_any_sender_receiver_difference_fails_closed() -> None:
    ledger, _, _, client = fixture()
    client.Export(request())
    actual = receiver(ledger)
    actual["requests"] = []
    result = ledger.close_window(actual)
    assert "receiver_window_differs" in result["gaps"]


def test_rpc_error_does_not_invent_an_empty_successful_response() -> None:
    ledger, events, wire, client = fixture()
    wire.failure = Retry()
    with pytest.raises(Retry):
        client.Export(request())
    assert ledger.attempts[0]["response_bytes"] is None
    assert ledger.attempts[0]["response_sha256"] is None
    assert ledger.attempts[0]["rpc_status"] == "UNAVAILABLE"
    assert not any(stage == "physical_response" for stage, _, _ in events)


@pytest.mark.parametrize("damage", ["bytes", "bool_count", "instance", "drain"])
def test_receiver_closing_exact_counts_instance_and_drain_are_required(damage: str) -> None:
    ledger, _, _, client = fixture()
    client.Export(request())
    actual = receiver(ledger)
    if damage == "bytes":
        actual["closing_bytes"] += 1
    elif damage == "bool_count":
        actual["failed_requests"] = False
    elif damage == "instance":
        actual["receiver_instance"] = str(uuid4())
    else:
        actual["receiver_drained"] = False
    assert "receiver_window_differs" in ledger.close_window(actual)["gaps"]


def test_whole_run_exports_continue_after_4096_without_dropping_or_reordering() -> None:
    ledger, _, wire, client = fixture()
    raw = request()
    for _ in range(4097):
        client.Export(raw)
    assert len(wire.calls) == len(ledger.attempts) == ledger.sequence == 4097
    assert all(row["receiver_ack_matches"] for row in ledger.attempts)
    assert not ledger.gaps and ledger.inflight == 0
    assert ledger.total_bytes == 4097 * len(raw.SerializeToString())
