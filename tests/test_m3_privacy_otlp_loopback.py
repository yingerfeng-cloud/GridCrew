"""Actual SDK protobuf and an owned receiver process, no business/model services."""

import copy
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from uuid import uuid4

import grpc  # type: ignore[import-untyped]
import pytest
from gridcrew_observability.export_binding import local_otlp_binding
from gridcrew_observability.metric_privacy import PrivacyMetricExporter
from gridcrew_observability.privacy_otlp import (
    AuditedOTLPMetricExporter,
    AuditedOTLPSpanExporter,
    OtlpWindowLedger,
    local_trace_provider,
)
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import ExportMetricsServiceRequest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader, MetricExportResult
from opentelemetry.sdk.resources import Resource

from scripts.m3_local_otlp import local_otlp
from scripts.m3_privacy_otlp_window import OwnedOtlpControlClient


def test_actual_trace_and_metrics_match_independent_receiver_originals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tmp_path.chmod(0o700)
    monkeypatch.setenv("OTEL_SDK_DISABLED", "false")
    # The fixed owned loopback channels must ignore the ambient proxy.
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    monkeypatch.setenv("no_proxy", "")
    publisher = uuid4()
    events: list[tuple[str, dict[str, Any], bytes]] = []
    marker = "synthetic-private-content-must-not-export"
    with local_otlp(tmp_path, "agent", enabled=True, privacy_publisher_instance=publisher) as owned:
        binding = local_otlp_binding()
        assert binding is not None
        ledger = OtlpWindowLedger(
            str(publisher),
            owned.instance,
            lambda kind, row, raw: events.append((kind, copy.deepcopy(row), raw)),
            enabled=True,
        )
        control = owned.privacy_window_control()
        trace_exporter = AuditedOTLPSpanExporter(
            ledger, endpoint=owned.endpoint, token=binding.token
        )
        metric_exporter = PrivacyMetricExporter(
            AuditedOTLPMetricExporter(ledger, endpoint=owned.endpoint, token=binding.token)
        )
        resource = Resource.create({"service.name": "gridcrew-worker-agent"})
        provider = local_trace_provider(trace_exporter, ledger, resource)
        reader = InMemoryMetricReader()
        meters = MeterProvider(resource=resource, metric_readers=[reader], shutdown_on_exit=False)
        tracer = provider.get_tracer("gridcrew")
        counter = meters.get_meter("gridcrew").create_counter(
            "gridcrew.http.server.requests", unit="{request}"
        )
        window = ledger.open_window(str(uuid4()), "a" * 64, "b" * 64)
        assert control.open(window)["window_id"] == window["window_id"]

        def span() -> None:
            with tracer.start_as_current_span(
                "gridcrew.temporal.dispatch.start", attributes={"model.prompt": marker}
            ):
                pass

        def metric() -> None:
            counter.add(
                1,
                {
                    "http.method": "GET",
                    "http.route": "/api/v1/tasks",
                    "http.response.status_code": 200,
                    "result": "success",
                },
            )
            data = reader.get_metrics_data()
            assert data is not None
            assert metric_exporter.export(data) is MetricExportResult.SUCCESS

        try:
            # Both independent fixed RPC services must be registered, including
            # concurrent exports from one source ledger.
            span()
            metric()
            with ThreadPoolExecutor(max_workers=2) as pool:
                first, second = pool.submit(span), pool.submit(metric)
                first.result(timeout=5)
                second.result(timeout=5)
            assert provider.force_flush(timeout_millis=5000)
        finally:
            # Finish possible SDK output while the source window is still open.
            meters.shutdown(timeout_millis=5000)
            metric_exporter.shutdown(timeout_millis=5000)
            provider.shutdown()
        receiver_closing = control.close(window)
        closing = ledger.close_window(receiver_closing)
        assert closing["transport_consistent"], closing["gaps"]
        assert not closing["scope_completeness_claimed"]
        assert closing["trace_processor"]["shutdown_completed"]
        assert len(closing["attempts"]) == 4
        persisted = json.loads(
            (owned.directory / f"window-{window['window_id']}-closing.json").read_bytes()
        )
        assert persisted == receiver_closing
        control._channel.close()
    assert owned.process.poll() == 0
    received = json.loads((owned.directory / "receiver.json").read_bytes())
    capture_end = json.loads(
        (owned.directory / f"window-{owned.instance}-capture.json").read_bytes()
    )
    assert received["receiver_drained"] and not received["failed_requests"]
    assert not capture_end["failed_requests"] and not capture_end["rejected_requests"]
    assert not capture_end["unavailable_codes"]
    assert capture_end["last_window"] == receiver_closing
    requests = [(row, raw) for kind, row, raw in events if kind == "request"]
    assert len(requests) == len(received["batches"]) == 4
    assert {row["kind"] for row in received["batches"]} == {"traces", "metrics"}
    for (sent, raw), independent in zip(requests, received["batches"], strict=True):
        original = (owned.directory / independent["file"]).read_bytes()
        assert original == raw
        assert independent["sha256"] == sent["request_sha256"] == hashlib.sha256(raw).hexdigest()
        assert len(raw) == independent["bytes"] == sent["request_bytes"]
        assert marker.encode() not in raw and binding.token.encode() not in raw
        decoder = (
            ExportTraceServiceRequest if sent["kind"] == "traces" else ExportMetricsServiceRequest
        )
        decoder.FromString(original)


def test_rejected_control_is_preserved_in_actual_receiver_final_capture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tmp_path.chmod(0o700)
    monkeypatch.setenv("OTEL_SDK_DISABLED", "false")
    with local_otlp(tmp_path, "tool", enabled=True, privacy_publisher_instance=uuid4()) as owned:
        channel = grpc.insecure_channel(
            owned.endpoint.removeprefix("http://"),
            options=(("grpc.enable_http_proxy", 0), ("grpc.enable_retries", 0)),
        )
        try:
            wrong = OwnedOtlpControlClient(channel, "0" * 64)
            with pytest.raises(grpc.RpcError) as error:
                wrong.open(
                    {
                        "window_id": str(uuid4()),
                        "run_id": str(uuid4()),
                        "publisher_instance": str(owned.privacy_publisher_instance),
                        "receiver_instance": owned.instance,
                        "opening_sequence": 0,
                        "opening_bytes": 0,
                    }
                )
            assert error.value.code() is grpc.StatusCode.UNAUTHENTICATED
        finally:
            channel.close()
    end = json.loads((owned.directory / f"window-{owned.instance}-capture.json").read_bytes())
    assert end["rejected_requests"] == 1
    assert "receiver_control_authentication_failed" in end["unavailable_codes"]
    assert not end["scope_completeness_claimed"]
