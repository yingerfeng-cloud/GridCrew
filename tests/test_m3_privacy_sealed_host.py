"""Pure decoder tests using actual encoders/producers and memory I/O ports only."""

import copy
import json
import logging
from collections.abc import Sequence
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_observability import privacy_otlp
from gridcrew_observability import privacy_sealed_host as m
from gridcrew_observability.privacy import PrivacyLogFormatter, safe_log_event, safe_span_name
from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import ExportMetricsServiceRequest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
    ExportTraceServiceResponse,
)
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult

from tests.test_m3_privacy_http_producer import exchange
from tests.test_m3_privacy_http_producer import fixture as http_fixture
from tests.test_m3_privacy_otlp_producer import fixture as otlp_fixture

type Record = tuple[str, dict[str, Any], bytes]


async def http_originals() -> list[Record]:
    capture, _, records, _ = http_fixture()
    await exchange(capture)
    capture.close_window()
    capture.inspect_window(capture.last_closed["run_id"])
    return records


def otlp_originals(metrics: bool = False, native_metrics: bool = False) -> list[Record]:
    records: list[Record]
    ledger, records, _, client = otlp_fixture()

    class Exporter(SpanExporter):
        def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
            client.Export(encode_spans(spans))
            return SpanExportResult.SUCCESS

        def shutdown(self) -> None:
            pass

        def force_flush(self, timeout_millis: int = 30000) -> bool:
            return True

    provider = privacy_otlp.local_trace_provider(
        Exporter(), ledger, Resource({"service.name": "gridcrew-api"})
    )
    with provider.get_tracer("gridcrew").start_as_current_span("observation"):
        pass
    if metrics:
        from tests.test_m3_privacy_otlp_producer import Wire

        packet = ExportMetricsServiceRequest(
            resource_metrics=cast(
                Any,
                [
                    {
                        "resource": {
                            "attributes": [
                                {"key": "service.name", "value": {"string_value": "gridcrew-api"}}
                            ]
                        },
                        "scope_metrics": [
                            {
                                "scope": {"name": "gridcrew"},
                                "metrics": [
                                    {
                                        "name": "gridcrew.service.starts",
                                        "unit": "{start}",
                                        "description": "GridCrew service starts",
                                        "sum": {
                                            "is_monotonic": True,
                                            "aggregation_temporality": 2,
                                            "data_points": [
                                                {
                                                    "as_int": 1,
                                                    "attributes": [
                                                        {
                                                            "key": "gridcrew.service.name",
                                                            "value": {
                                                                "string_value": "gridcrew-api"
                                                            },
                                                        }
                                                    ],
                                                }
                                            ],
                                        },
                                    }
                                ],
                            }
                        ],
                    }
                ],
            )
        )
        privacy_otlp.AuditedExportClient(Wire(), ledger, "metrics").Export(packet)
    if native_metrics:
        from gridcrew_observability.metric_privacy import safe_metrics_data
        from opentelemetry.exporter.otlp.proto.common.metrics_encoder import encode_metrics
        from opentelemetry.sdk.metrics import MeterProvider
        from opentelemetry.sdk.metrics.export import MetricExporter, MetricExportResult, MetricsData

        from tests.test_m3_privacy_otlp_producer import Wire

        metric_client = privacy_otlp.AuditedExportClient(Wire(), ledger, "metrics")

        class MetricWireExporter(MetricExporter):
            def export(
                self, metrics_data: MetricsData, timeout_millis: float = 10000, **kwargs: Any
            ) -> MetricExportResult:
                metric_client.Export(encode_metrics(safe_metrics_data(metrics_data)))
                return MetricExportResult.SUCCESS

            def force_flush(self, timeout_millis: float = 10000) -> bool:
                return True

            def shutdown(self, timeout_millis: float = 30000, **kwargs: Any) -> None:
                pass

        reader = privacy_otlp.AuditedPeriodicExportingMetricReader(
            MetricWireExporter(),
            ledger,
            enabled=True,
            export_interval_millis=60000,
        )
        meters = MeterProvider(
            metric_readers=[reader],
            resource=Resource({"service.name": "gridcrew-api"}),
            shutdown_on_exit=False,
        )
        counter = meters.get_meter("gridcrew").create_counter(
            "gridcrew.service.starts", unit="{start}", description="GridCrew service starts"
        )
        counter.add(1, {"gridcrew.service.name": "gridcrew-api"})
        assert reader.force_flush(timeout_millis=5000) is True
        meters.shutdown(timeout_millis=5000)
    provider.shutdown()
    window = dict(ledger.window)
    requests = [(row, raw) for kind, row, raw in records if kind == "request"]
    receiver = {
        **window,
        "closing_sequence": ledger.sequence,
        "closing_bytes": ledger.total_bytes,
        "requests": [
            {k: row[k] for k in ("sequence", "kind", "request_bytes", "request_sha256")}
            for row, _ in requests
        ],
        "failed_requests": 0,
        "rejected_requests": 0,
        "receiver_drained": True,
    }
    ledger.close_window(receiver)
    independent = {
        "profile": "gridcrew.local-otlp-receive.v1",
        "instance": window["receiver_instance"],
        "receiver_closed": True,
        "receiver_drained": True,
        "failed_requests": 0,
        "rejected_requests": 0,
        "received_bytes": ledger.total_bytes,
        "batches": [
            {
                "sequence": row["sequence"],
                "kind": row["kind"],
                "bytes": len(raw),
                "sha256": m._sha(raw),
            }
            for row, raw in requests
        ],
    }
    records.append(("otlp_receiver", {}, json.dumps(independent).encode()))
    records.extend(
        (
            "otlp_receiver_request",
            {
                "receiver_instance": window["receiver_instance"],
                "sequence": row["sequence"],
                "kind": row["kind"],
                "bytes": len(raw),
                "sha256": m._sha(raw),
            },
            raw,
        )
        for row, raw in requests
    )
    return records


def logs(raw: bytes) -> list[Record]:
    return [
        ("process_run_stdout", {"epoch": "test-native-epoch"}, raw),
        ("process_run_stderr", {"epoch": "test-native-epoch"}, b""),
    ]


async def test_actual_http_codec_all_originals_return_transport_facts_without_IAM_claim() -> None:
    result = m.decode_sealed_http(await http_originals())
    assert not result.violations and not result.unavailable_codes
    assert len(result.members) == 3
    assert not hasattr(result, "privacy_passed")
    assert not any("authorization_raw_json" in member.native_identity for member in result.members)


@pytest.mark.parametrize(
    ("method", "path", "status", "payload", "violation", "unverified"),
    [
        ("GET", "/api/v1/me", 200, b'{"csrf_token":"test-only"}', True, False),
        ("PUT", "/api/v1/me/selected-tenant", 200, b'{"csrf_token":"test-only"}', True, False),
        ("GET", "/api/v1/me", 401, b'{"error":"unauthenticated"}', False, False),
        ("GET", "/api/v1/me", 200, b'{"csrf_token":null}', False, True),
        ("GET", "/api/v1/me", 200, b"incomplete JSON", False, True),
    ],
)
async def test_replay_of_identity_bodies_recorded_by_the_old_producer(
    method: str,
    path: str,
    status: int,
    payload: bytes,
    violation: bool,
    unverified: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gridcrew_observability import privacy_http

    capture, app, records, _ = http_fixture(path, method=method)
    app.messages[0]["status"] = status
    app.messages[1]["body"], app.messages[2]["body"] = payload[:8], payload[8:]
    with monkeypatch.context() as legacy:
        legacy.setattr(privacy_http, "csrf_response_route", lambda _: False)
        await exchange(capture, method=method)
    capture.close_window()
    report = m.decode_sealed_http(records)
    assert ("http_csrf_token_archived" in report.violations) is violation
    assert ("http_credential_response_unverifiable" in report.unavailable_codes) is unverified
    assert "test-only" not in repr(report)
    if violation:
        missing_eof = [row for row in records if row[0] != "http_response_eof_sent"]
        partial = m.decode_sealed_http(missing_eof)
        assert "http_csrf_token_archived" in partial.violations and partial.unavailable_codes


@pytest.mark.parametrize(
    "kind",
    [
        "http_opening",
        "http_closing",
        "http_response_chunk",
        "http_response_eof_sent",
        "http_exchange_start",
        "http_exchange_end",
        "http_original_authorizations",
    ],
)
async def test_each_missing_http_original_is_not_complete(kind: str) -> None:
    records = await http_originals()
    records.pop(next(i for i, (name, _, _) in enumerate(records) if name == kind))
    assert m.decode_sealed_http(records).unavailable_codes


async def test_http_late_native_exchange_and_equal_length_byte_mutation_are_retained() -> None:
    records = await http_originals()
    index = next(i for i, (kind, _, _) in enumerate(records) if kind == "http_response_chunk")
    kind, row, raw = records[index]
    records[index] = kind, row, bytes([raw[0] ^ 1]) + raw[1:]
    assert "http_response_original_chunk_differs" in m.decode_sealed_http(records).unavailable_codes
    records.append(("http_late_exchange", dict(row), b""))
    assert "http_unknown_late_or_excluded_source" in m.decode_sealed_http(records).unavailable_codes


def test_actual_trace_and_metric_encoders_match_physical_independent_raws() -> None:
    result = m.decode_sealed_otlp(otlp_originals(metrics=True))
    assert not result.violations
    # Existing exporter has no native metric-reader source, never invent its drain.
    assert result.unavailable_codes == ("metric_native_drain_original_unavailable",)
    assert len(result.members) == 4


@pytest.mark.parametrize(
    "missing",
    [
        "request",
        "physical_response",
        "response",
        "otlp_receiver",
        "otlp_receiver_request",
        "closing",
    ],
)
def test_each_missing_otlp_original_is_not_complete(missing: str) -> None:
    records = otlp_originals()
    records.pop(next(i for i, (name, _, _) in enumerate(records) if name == missing))
    assert set(m.decode_sealed_otlp(records).unavailable_codes) - {
        "metric_native_drain_original_unavailable"
    }


def mutate_trace(carrier: str) -> Any:
    raw = next(raw for kind, _, raw in otlp_originals() if kind == "request")
    packet = ExportTraceServiceRequest.FromString(raw)
    resource = packet.resource_spans[0]
    group = resource.scope_spans[0]
    span = group.spans[0]
    if carrier == "span":
        span.name = "private business prose"
    elif carrier == "resource":
        resource.resource.attributes.add(
            key="credential", value={"string_value": "synthetic-secret"}
        )
    elif carrier == "scope":
        group.scope.version = "synthetic-secret"
    elif carrier == "status":
        span.status.message = "synthetic-secret"
    elif carrier == "event":
        span.events.add(name="raw-secret")
    elif carrier == "link":
        span.links.add(trace_id=b"1" * 16, span_id=b"2" * 8, trace_state="secret=value")
    elif carrier == "attribute":
        span.attributes.add(key="credential", value={"string_value": "synthetic-secret"})
    return packet


@pytest.mark.parametrize(
    "carrier", ["span", "resource", "scope", "status", "event", "link", "attribute"]
)
def test_every_trace_text_carrier_is_checked(carrier: str) -> None:
    report = m._Report()
    m._trace(mutate_trace(carrier), report)
    assert report.violations


def test_metric_exemplar_attributes_and_unregistered_metadata_are_checked() -> None:
    records = otlp_originals(metrics=True)
    raw = next(
        raw for kind, meta, raw in records if kind == "request" and meta["kind"] == "metrics"
    )
    packet = ExportMetricsServiceRequest.FromString(raw)
    metric = packet.resource_metrics[0].scope_metrics[0].metrics[0]
    metric.sum.data_points[0].exemplars.add(
        as_int=1,
        filtered_attributes=[{"key": "credential", "value": {"string_value": "synthetic-secret"}}],
    )
    report = m._Report()
    m._metrics(packet, report)
    assert "otlp_unapproved_metric_labels" in report.violations
    metric.metadata.add(key="private", value={"string_value": "raw"})
    report = m._Report()
    m._metrics(packet, report)
    assert "otlp_unapproved_metric_metadata" in report.violations


def test_unknown_wire_and_hidden_duplicate_attribute_are_not_dropped() -> None:
    raw = next(raw for kind, _, raw in otlp_originals() if kind == "request")
    report = m._Report()
    m._protobuf(raw + b"\xa0\x06\x01", ExportTraceServiceRequest, report)
    assert "otlp_unknown_protobuf_fields" in report.gaps
    packet = mutate_trace("attribute")
    attrs = packet.resource_spans[0].scope_spans[0].spans[0].attributes
    attrs.add(key="credential", value={"string_value": "another-secret"})
    report = m._Report()
    m._trace(packet, report)
    assert "otlp_duplicate_attribute_key" in report.gaps and report.violations


def test_safe_structlog_and_real_dependency_formatter_are_idempotently_verified() -> None:
    record = logging.LogRecord(
        "temporalio.worker", logging.ERROR, "", 0, "Completing activity as failed", (), None
    )
    record.exc_info = (
        RuntimeError,
        RuntimeError("synthetic secret must not leave formatter"),
        None,
    )
    raw = (
        json.dumps(safe_log_event({"event": "http_request_completed", "level": "info"})).encode()
        + b"\n"
        + PrivacyLogFormatter().format(record).encode()
        + b"\n"
    )
    result = m.decode_sealed_logs(logs(raw))
    assert not result.violations and not result.unavailable_codes


@pytest.mark.parametrize(
    "raw",
    [
        b"unstructured native text\n",
        b'{"event":"application_log","event":"application_log"}\n',
        b'{"event":NaN}\n',
    ],
)
def test_non_json_ambiguous_or_nonfinite_logs_stay_unknown(raw: bytes) -> None:
    assert m.decode_sealed_logs(logs(raw)).unavailable_codes


def test_actual_extra_json_log_field_is_a_violation_without_echoing_secret() -> None:
    result = m.decode_sealed_logs(logs(b'{"event":"application_log","api_key":"synthetic"}\n'))
    assert result.violations == ("run_log_unapproved_export_fields",)
    assert "synthetic" not in repr(result)


def test_outer_ledger_order_is_part_of_source_digest() -> None:
    records = logs(b'{"event":"application_log"}\n')
    assert (
        m.decode_sealed_logs(records).source_checksum
        != m.decode_sealed_logs(records[::-1]).source_checksum
    )


def metric_native_originals(monkeypatch: pytest.MonkeyPatch) -> Any:
    from tests.test_m3_privacy_metric_reader import prepared

    _, reader, provider, ledger, events = prepared(monkeypatch)
    try:
        assert reader.force_flush(timeout_millis=5000) is True
    finally:
        provider.shutdown(timeout_millis=5000)
    reader.native_closing()
    return events, {key: ledger.window[key] for key in m._WINDOW_KEYS}


def test_real_sdk_metric_reader_drain_is_replayed_without_inventing_aggregation_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    records, identity = metric_native_originals(monkeypatch)
    report = m._Report()
    m._metric_lifecycle(records, identity, report)
    assert not report.gaps
    assert report.identities and report.members
    identity = next(iter(report.identities.values()))
    assert identity["aggregation_drop_count"] is None
    assert identity["internal_measurement_coverage"] == "not_established"


@pytest.mark.parametrize("damage", ["missing", "raw", "inflight", "late", "flush"])
def test_metric_reader_original_changes_never_become_drained(
    monkeypatch: pytest.MonkeyPatch,
    damage: str,
) -> None:
    records, identity = metric_native_originals(monkeypatch)
    records = copy.deepcopy(records)
    if damage == "missing":
        records.pop(2)
    elif damage == "raw":
        kind, row, raw = records[2]
        records[2] = kind, row, raw + b" "
        # Whitespace does not change parsed semantic data; a changed payload does.
        records[2] = kind, row, json.dumps({**row, "operation": "corrupted"}).encode()
    elif damage == "inflight":
        records[-1][1]["inflight"]["export"] = 1
    elif damage == "late":
        records.append(copy.deepcopy(records[2]))
    else:
        index = next(
            i
            for i, (_, row, _) in enumerate(records)
            if row.get("operation") == "exporter_force_flush" and row.get("phase") == "end"
        )
        records[index][1]["result_bool"] = False
    report = m._Report()
    m._metric_lifecycle(records, identity, report)
    assert report.gaps


@pytest.mark.parametrize(
    "decoder", [m.decode_sealed_http, m.decode_sealed_otlp, m.decode_sealed_logs]
)
def test_empty_source_is_never_a_proven_zero_set(decoder: Any) -> None:
    result = decoder([])
    assert result.unavailable_codes and not result.members


async def test_combined_report_preserves_each_family_and_no_pass_field() -> None:
    records = [
        *await http_originals(),
        *otlp_originals(native_metrics=True),
        *logs(b'{"event":"application_log"}\n'),
    ]
    result = m.decode_sealed_host(records)
    assert not result.violations
    assert {member.face for member in result.members} == {
        "telemetry",
        "process_outputs",
        "read_exports",
    }
    assert not result.unavailable_codes


def test_complete_window_accepts_more_than_the_old_small_run_record_limit() -> None:
    records: tuple[tuple[str, dict[str, Any], bytes], ...] = tuple(
        ("software-source", {}, b"") for _ in range(65537)
    )
    assert len(m._originals(records)) == len(records)


@pytest.mark.parametrize("bound", ["MAX_RECORDS", "MAX_BYTES"])
def test_complete_window_still_rejects_excess_records_or_raw_bytes(
    monkeypatch: pytest.MonkeyPatch, bound: str
) -> None:
    monkeypatch.setattr(m, bound, 2)
    records: tuple[tuple[str, dict[str, Any], bytes], ...] = (("software-source", {}, b"raw"),) * (
        3 if bound == "MAX_RECORDS" else 1
    )
    with pytest.raises(ValueError, match="profile"):
        m._originals(records)


@pytest.mark.parametrize(
    "problem", ["extra_receive", "receiver_tail", "receiver_not_eof", "response_text"]
)
def test_independent_receiver_extra_tail_or_error_text_is_retained(problem: str) -> None:
    records = otlp_originals(native_metrics=True)
    if problem == "extra_receive":
        original = next(event for event in records if event[0] == "otlp_receiver_request")
        kind, meta, raw = original
        records.append((kind, {**meta, "sequence": 1000}, raw))
    elif problem in {"receiver_tail", "receiver_not_eof"}:
        index = next(i for i, (kind, _, _) in enumerate(records) if kind == "otlp_receiver")
        kind, meta, raw = records[index]
        original = json.loads(raw)
        if problem == "receiver_tail":
            original["batches"].append(
                {"sequence": 1000, "kind": "traces", "bytes": 1, "sha256": "x"}
            )
            original["received_bytes"] += 1
        else:
            original["receiver_closed"] = False
        records[index] = kind, meta, json.dumps(original).encode()
    else:
        index = next(i for i, (kind, _, _) in enumerate(records) if kind == "physical_response")
        kind, meta, raw = records[index]
        response = ExportTraceServiceResponse(
            partial_success=cast(Any, {"error_message": "synthetic-secret"})
        )
        records[index] = kind, meta, response.SerializeToString()
    report = m.decode_sealed_otlp(records)
    assert report.unavailable_codes or report.violations
    if problem == "response_text":
        assert "otlp_receiver_response_free_text" in report.violations
        assert "synthetic-secret" not in repr(report)


@pytest.mark.parametrize(
    "problem", ["declared_zero", "unknown_sdk", "missing_raw", "malformed_inventory"]
)
def test_native_diagnostic_and_bad_shapes_never_supply_missing_proof(
    monkeypatch: pytest.MonkeyPatch,
    problem: str,
) -> None:
    records, identity = metric_native_originals(monkeypatch)
    kind, meta, raw = records[-1]
    if problem == "declared_zero":
        meta["aggregation_drop_count"] = 0
    elif problem == "unknown_sdk":
        meta["sdk_version"] = "0.unknown"
    elif problem == "missing_raw":
        raw = b""
    else:
        meta["counts"] = None
    records[-1] = kind, meta, raw
    report = m._Report()
    m._decode_family(
        "metric",
        lambda items, result: m._metric_lifecycle(items, identity, result),
        records,
        report,
    )
    assert report.gaps


def test_actual_projected_fallback_span_name_is_valid_but_invalid_native_flags_are_gap() -> None:
    raw = next(raw for kind, _, raw in otlp_originals() if kind == "request")
    packet = ExportTraceServiceRequest.FromString(raw)
    span = packet.resource_spans[0].scope_spans[0].spans[0]
    span.name = safe_span_name("RunWorkflow:__unregistered__")
    report = m._Report()
    m._trace(packet, report)
    assert not report.violations and not report.gaps
    span.flags = 0
    report = m._Report()
    m._trace(packet, report)
    assert "otlp_span_native_flags_unrecognized" in report.gaps


def test_unknown_metric_reader_kind_or_foreign_native_publisher_receiver_is_gap() -> None:
    base = otlp_originals(native_metrics=True)
    original = next(row for kind, row, _ in base if kind == "metric_reader_native")
    for damage in ("kind", "publisher_instance", "receiver_instance"):
        records = copy.deepcopy(base)
        row = copy.deepcopy(original)
        kind = "metric_reader_future" if damage == "kind" else "metric_reader_native"
        if damage != "kind":
            row[damage] = str(uuid4())
        raw = json.dumps(row, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        records.append((kind, row, raw))
        report = m.decode_sealed_otlp(records)
        assert "metric_native_unregistered_or_unknown_source" in report.unavailable_codes
