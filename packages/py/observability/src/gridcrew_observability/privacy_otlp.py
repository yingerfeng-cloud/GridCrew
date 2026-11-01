"""Private candidate: audited local OTLP calls, never a privacy qualification.

No channel, process, file, environment or credential is opened on import. Hosts
provide a durable sink and actual receiver-window originals. Sink events retain
physical protobuf bytes; the sink must commit before returning. Consistency of
these records is not authority, process coverage or a complete privacy verdict.
"""

from __future__ import annotations

import hashlib
import threading
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import grpc  # type: ignore[import-untyped]
from opentelemetry.context import (
    _SUPPRESS_INSTRUMENTATION_KEY,
    attach,
    detach,
    set_value,
)
from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import (
    ExportMetricsServiceResponse,
)
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceResponse
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, Span, SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.sdk.trace.sampling import ALWAYS_ON

Sink = Callable[[str, dict[str, Any], bytes], None]
MAX_BATCH_BYTES = 4 * 1024 * 1024
MAX_WINDOW_BYTES = 512 * 1024 * 1024
MAX_ATTEMPTS = 4096
_PREFIX = "x-gridcrew-otlp-"


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _uuid(value: str) -> str:
    if str(UUID(value)) != value or not UUID(value).int:
        raise ValueError("exact nonzero UUID required")
    return value


class OtlpWindowLedger:
    """Single publisher/receiver epoch; independently opened, nonoverlapping Runs."""

    def __init__(
        self, publisher_instance: str, receiver_instance: str, sink: Sink, *, enabled: bool = False
    ) -> None:
        if enabled is not True:
            raise ValueError("OTLP audit is disabled")
        self.publisher_instance = _uuid(publisher_instance)
        self.receiver_instance = _uuid(receiver_instance)
        self.sink = sink
        self.lock = threading.RLock()
        # A shared trace/metric ledger must preserve the physical receive order,
        # not just allocate request sequence numbers under a short state lock.
        # The synchronous span processor also holds this state lock when it
        # exports. Reuse it rather than introducing an inverted second lock.
        self.export_lock = self.lock
        self.sequence = self.total_bytes = self.inflight = 0
        self.response_bytes = 0
        self.window: dict[str, Any] | None = None
        self.attempts: list[dict[str, Any]] = []
        self.gaps: set[str] = set()
        self.used_runs: set[str] = set()
        self.processor: SynchronousAuditSpanProcessor | None = None

    def _emit(self, stage: str, row: dict[str, Any], raw: bytes = b"") -> None:
        try:
            self.sink(stage, dict(row), raw)
        except BaseException:
            self.gaps.add("audit_sink_failed")
            raise

    def open_window(self, run_id: str, plan_checksum: str, scope_checksum: str) -> dict[str, Any]:
        with self.lock:
            _uuid(run_id)
            if self.window is not None or self.inflight or run_id in self.used_runs:
                raise ValueError("fresh nonoverlapping Run window required")
            if any(
                len(v) != 64 or any(c not in "0123456789abcdef" for c in v)
                for v in (plan_checksum, scope_checksum)
            ):
                raise ValueError("exact plan and scope checksums required")
            self.used_runs.add(run_id)
            self.gaps = set()
            self.attempts = []
            self.window = {
                "profile": "gridcrew.private-otlp-window.v1",
                "window_id": str(uuid4()),
                "run_id": run_id,
                "plan_checksum": plan_checksum,
                "scope_checksum": scope_checksum,
                "publisher_instance": self.publisher_instance,
                "receiver_instance": self.receiver_instance,
                "opened_at": _now(),
                "opening_sequence": self.sequence,
                "opening_bytes": self.total_bytes,
                "opening_response_bytes": self.response_bytes,
            }
            if self.processor is not None:
                self.processor.opening()
            self._emit("opening", self.window)
            return dict(self.window)

    def begin(self, kind: str, raw: bytes) -> dict[str, Any]:
        with self.lock:
            if self.window is None:
                self.gaps.add("physical_export_outside_window")
                self._emit("gap", {"gap": "physical_export_outside_window", "at": _now()})
                raise ValueError("physical export needs an open Run window")
            if (
                kind not in {"traces", "metrics"}
                or not raw
                or len(raw) > MAX_BATCH_BYTES
                or len(self.attempts) >= MAX_ATTEMPTS
                or self.total_bytes - self.window["opening_bytes"] + len(raw)
                > MAX_WINDOW_BYTES - (self.response_bytes - self.window["opening_response_bytes"])
            ):
                self.gaps.add("capture_bound_reached")
                raise ValueError("bounded OTLP physical capture required")
            self.sequence += 1
            row = {
                **self.window,
                "sequence": self.sequence,
                "kind": kind,
                "request_bytes": len(raw),
                "request_sha256": hashlib.sha256(raw).hexdigest(),
                "started_at": _now(),
                "outcome": "unknown",
            }
            # An unsuccessful durable intent cannot result in a physical call.
            self._emit("request", row, raw)
            self.total_bytes += len(raw)
            self.inflight += 1
            self.attempts.append(row)
            return row

    def finish(
        self,
        row: dict[str, Any],
        response: bytes | None,
        acknowledgments: Mapping[str, str],
        *,
        error: str | None = None,
        rpc_status: str | None = None,
    ) -> None:
        with self.lock:
            try:
                if response is None:
                    row.update(
                        finished_at=_now(),
                        outcome="rpc_error",
                        error_type=error,
                        rpc_status=rpc_status,
                        response_bytes=None,
                        response_sha256=None,
                    )
                    self.gaps.add("physical_rpc_error")
                    self._emit("rpc_error", row)
                    return
                if (
                    len(response) > MAX_BATCH_BYTES
                    or self.window is None
                    or self.response_bytes - self.window["opening_response_bytes"] + len(response)
                    > MAX_WINDOW_BYTES - (self.total_bytes - self.window["opening_bytes"])
                ):
                    raise ValueError("bounded OTLP response required")
                self.response_bytes += len(response)
                row.update(
                    finished_at=_now(),
                    response_bytes=len(response),
                    response_sha256=hashlib.sha256(response).hexdigest(),
                )
                # Preserve actual bytes even when protobuf decoding or acknowledgment fails.
                self._emit("physical_response", row, response)
                expected = {
                    "receiver": self.receiver_instance,
                    "publisher": self.publisher_instance,
                    "window": row["window_id"],
                    "sequence": str(row["sequence"]),
                    "sha256": row["request_sha256"],
                }
                if error is not None:
                    row.update(outcome="rpc_error", error_type=error)
                    self.gaps.add("physical_rpc_error")
                else:
                    schema = (
                        ExportTraceServiceResponse
                        if row["kind"] == "traces"
                        else ExportMetricsServiceResponse
                    )
                    reply = schema.FromString(response)
                    partial = reply.partial_success
                    rejected = (
                        reply.partial_success.rejected_spans
                        if isinstance(reply, ExportTraceServiceResponse)
                        else reply.partial_success.rejected_data_points
                    )
                    row.update(
                        outcome="response",
                        rejected_items=rejected,
                        partial_message_present=bool(partial.error_message),
                        receiver_ack_matches=dict(acknowledgments) == expected,
                    )
                    if rejected or partial.error_message:
                        self.gaps.add("partial_success")
                    if dict(acknowledgments) != expected:
                        self.gaps.add("receiver_ack_unbound")
                self._emit("response", row)
            except BaseException:
                self.gaps.add("response_not_fully_recorded")
                raise
            finally:
                self.inflight -= 1

    def close_window(self, receiver: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Compare actual receiver originals; this reports bounded consistency only.

        Host provenance, process output EOF, metrics reader drain and all-source
        coverage are independently required and cannot be supplied as pass booleans.
        """
        with self.lock:
            if self.window is None or self.inflight:
                raise ValueError("open window with no in-flight physical calls required")
            gaps = set(self.gaps)
            if self.processor is None:
                gaps.add("trace_processor_unbound")
                trace = None
            else:
                trace = self.processor.snapshot()
                if trace["active_spans"] or trace["unsampled_spans"] or trace["dropped_items"]:
                    gaps.add("trace_recording_incomplete")
                if trace["failed_exports"] or not trace["flush_completed"]:
                    gaps.add("trace_processor_not_drained")
            expected = [
                {k: a[k] for k in ("sequence", "kind", "request_bytes", "request_sha256")}
                for a in self.attempts
            ]
            if receiver is None:
                gaps.add("receiver_closing_missing")
            elif (
                any(
                    receiver.get(k) != self.window[k]
                    for k in ("window_id", "run_id", "publisher_instance", "receiver_instance")
                )
                or receiver.get("opening_sequence") != self.window["opening_sequence"]
                or receiver.get("closing_sequence") != self.sequence
                or receiver.get("opening_bytes") != self.window["opening_bytes"]
                or receiver.get("closing_bytes") != self.total_bytes
                or any(
                    type(receiver.get(k)) is not int
                    for k in (
                        "opening_sequence",
                        "closing_sequence",
                        "opening_bytes",
                        "closing_bytes",
                        "failed_requests",
                        "rejected_requests",
                    )
                )
                or receiver.get("requests") != expected
                or receiver.get("failed_requests") != 0
                or receiver.get("rejected_requests") != 0
                or receiver.get("receiver_drained") is not True
            ):
                gaps.add("receiver_window_differs")
            result = {
                **self.window,
                "closed_at": _now(),
                "closing_sequence": self.sequence,
                "closing_bytes": self.total_bytes,
                "attempts": list(self.attempts),
                "closing_response_bytes": self.response_bytes,
                "trace_processor": trace,
                "gaps": sorted(gaps),
                "transport_consistent": not gaps,
                "scope_completeness_claimed": False,
                "independent_requirements": [
                    "receiver_original_provenance",
                    "metrics_reader_drain",
                    "process_roster_and_outputs_EOF",
                    "Run_coverage_and_privacy_verifier",
                ],
            }
            self._emit("closing", result)
            self.window = None
            return result


class AuditedExportClient:
    """A raw gRPC unary callable: one record per actual SDK Export invocation.

    Install again on every SDK channel reinitialization. The callable must use
    identity byte serialization, disabled gRPC Core retries and the owned channel.
    No request metadata, nonce, provider credential or RPC error body is archived.
    """

    def __init__(self, raw_export: Any, ledger: OtlpWindowLedger, kind: str) -> None:
        self.raw_export, self.ledger, self.kind = raw_export, ledger, kind

    def Export(self, request: Any, metadata: Any = (), timeout: float | None = None) -> Any:
        with self.ledger.export_lock:
            return self._export(request, metadata, timeout)

    def _export(self, request: Any, metadata: Any, timeout: float | None) -> Any:
        raw = request.SerializeToString()
        row = self.ledger.begin(self.kind, raw)
        headers = tuple(metadata or ()) + tuple(
            (_PREFIX + key, str(value))
            for key, value in {
                "publisher": self.ledger.publisher_instance,
                "receiver": self.ledger.receiver_instance,
                "window": row["window_id"],
                "run": row["run_id"],
                "sequence": row["sequence"],
                "sha256": row["request_sha256"],
            }.items()
        )
        try:
            response, call = self.raw_export.with_call(raw, metadata=headers, timeout=timeout)
        except BaseException as error:
            status = None
            if isinstance(error, grpc.RpcError):
                try:
                    code = error.code()
                    status = code.name if isinstance(code, grpc.StatusCode) else None
                except Exception:
                    with self.ledger.lock:
                        self.ledger.gaps.add("rpc_status_unavailable")
            self.ledger.finish(row, None, {}, error=type(error).__name__, rpc_status=status)
            raise
        try:
            pairs = [
                (k.removeprefix(_PREFIX), v)
                for k, v in (call.trailing_metadata() or ())
                if k.startswith(_PREFIX)
            ]
            ack = dict(pairs)
            if len(ack) != len(pairs):
                ack = {}  # Duplicate metadata is not an exact acknowledgment.
        except Exception:
            self.ledger.finish(row, response, {}, error="invalid_response_metadata")
            raise
        self.ledger.finish(row, response, ack)
        schema = (
            ExportTraceServiceResponse if self.kind == "traces" else ExportMetricsServiceResponse
        )
        return schema.FromString(response)


class _AuditedExporter:
    _audit_kind: str
    _client: Any

    def _initialize_channel_and_stub(self) -> None:
        super()._initialize_channel_and_stub()  # type: ignore[misc]
        name = "TraceService" if self._audit_kind == "traces" else "MetricsService"
        service = "trace" if self._audit_kind == "traces" else "metrics"
        # The raw callable receives the same bytes that were durably archived.
        physical = self._channel.unary_unary(  # type: ignore[attr-defined]
            f"/opentelemetry.proto.collector.{service}.v1.{name}/Export"
        )
        self._client = AuditedExportClient(physical, self._audit_ledger, self._audit_kind)

    def __init__(self, ledger: OtlpWindowLedger, *, endpoint: str, token: str) -> None:
        from urllib.parse import urlparse

        parsed = urlparse(endpoint)
        if (
            parsed.scheme != "http"
            or parsed.hostname != "127.0.0.1"
            or parsed.username
            or parsed.password
            or parsed.path
            or parsed.query
            or parsed.fragment
            or parsed.port is None
            or not 1024 <= parsed.port <= 65535
            or len(token) != 64
            or any(c not in "0123456789abcdef" for c in token)
        ):
            raise ValueError("exact owned loopback endpoint and private nonce required")
        self._audit_ledger = ledger
        super().__init__(  # type: ignore[call-arg]
            endpoint=endpoint,
            insecure=True,
            headers=(("x-gridcrew-local-telemetry", token),),
            timeout=3,
            channel_options=(("grpc.enable_http_proxy", 0), ("grpc.enable_retries", 0)),
        )


class AuditedOTLPSpanExporter(_AuditedExporter, OTLPSpanExporter):
    _audit_kind = "traces"


class AuditedOTLPMetricExporter(_AuditedExporter, OTLPMetricExporter):
    _audit_kind = "metrics"


class SynchronousAuditSpanProcessor(SpanProcessor):
    """No batch queue. Errors remain evidence instead of escaping into business code."""

    def __init__(self, exporter: SpanExporter, ledger: OtlpWindowLedger) -> None:
        if ledger.processor is not None:
            raise ValueError("one owned trace processor per publisher required")
        self.exporter, self.ledger = exporter, ledger
        self.active: set[int] = set()
        self.unsampled = self.dropped = self.failed = 0
        self.closed = False
        self.generation = 0
        self.flushed_generation = -1
        ledger.processor = self

    def opening(self) -> None:
        if self.active or self.closed:
            raise ValueError("fresh live processor with no prior active spans required")
        self.unsampled = self.dropped = self.failed = 0
        self.flushed_generation = -1

    def on_start(self, span: Span, parent_context: Any = None) -> None:
        with self.ledger.lock:
            self.generation += 1
            self.active.add(span.get_span_context().span_id)

    def on_end(self, span: ReadableSpan) -> None:
        with self.ledger.lock:
            self.generation += 1
            context = span.get_span_context()
            if context is None:
                self.failed += 1
                self.ledger.gaps.add("span_context_missing")
                return
            self.active.discard(context.span_id)
            self.dropped += sum(
                getattr(span, k, 0)
                for k in ("dropped_attributes", "dropped_events", "dropped_links")
            )
            self.dropped += sum(e.dropped_attributes for e in span.events)
            self.dropped += sum(link.dropped_attributes for link in span.links)
            if not context.trace_flags.sampled:
                self.unsampled += 1
                return
            if self.closed:
                self.failed += 1
                self.ledger.gaps.add("span_after_shutdown")
                return
            token = attach(set_value(_SUPPRESS_INSTRUMENTATION_KEY, True))
            try:
                if self.exporter.export((span,)) is not SpanExportResult.SUCCESS:
                    self.failed += 1
            except Exception:
                self.failed += 1
            finally:
                detach(token)

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        with self.ledger.lock:
            self.flushed_generation = -1
            try:
                result = self.exporter.force_flush(timeout_millis)
            except Exception:
                self.failed += 1
                self.ledger.gaps.add("trace_flush_failed")
                return False
            valid = result is True and not self.active and self.failed == 0
            self.flushed_generation = self.generation if valid else -1
            return valid

    def shutdown(self) -> None:
        with self.ledger.lock:
            try:
                self.force_flush()
                self.exporter.shutdown()
            except Exception:
                self.failed += 1
                raise
            finally:
                self.closed = True

    def snapshot(self) -> dict[str, Any]:
        return {
            "profile": "synchronous_no_batch_queue",
            "active_spans": len(self.active),
            "unsampled_spans": self.unsampled,
            "dropped_items": self.dropped,
            "failed_exports": self.failed,
            "shutdown_completed": self.closed,
            "flush_completed": self.flushed_generation == self.generation,
        }


def local_trace_provider(
    exporter: SpanExporter, ledger: OtlpWindowLedger, resource: Resource | None = None
) -> TracerProvider:
    """Explicit provider; does not replace global providers or start a service."""
    provider = TracerProvider(resource=resource, sampler=ALWAYS_ON, shutdown_on_exit=False)
    from gridcrew_observability.privacy import PrivacySpanExporter

    provider.add_span_processor(
        SynchronousAuditSpanProcessor(PrivacySpanExporter(exporter), ledger)
    )
    return provider
