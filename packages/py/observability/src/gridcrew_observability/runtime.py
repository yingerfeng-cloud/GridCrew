"""Structured logging, traces, and metrics for GridCrew services."""

from __future__ import annotations

import logging
import sys
from dataclasses import dataclass
from typing import Any

import structlog
from gridcrew_config import Settings
from opentelemetry import metrics, trace
from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
from opentelemetry.metrics import Counter, Histogram, Meter
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.sampling import ALWAYS_ON
from opentelemetry.trace import Tracer

from gridcrew_observability.export_binding import local_otlp_binding
from gridcrew_observability.metric_privacy import PrivacyMetricExporter
from gridcrew_observability.privacy import (
    PrivacyLogFormatter,
    PrivacySpanExporter,
    redact_log_event,
    safe_process_exception,
)


@dataclass(slots=True)
class ObservabilityRuntime:
    tracer: Tracer
    meter: Meter
    service_start_counter: Counter
    request_counter: Counter
    request_duration_ms: Histogram
    authorization_counter: Counter
    artifact_operation_counter: Counter
    artifact_operation_duration_ms: Histogram
    trace_provider: TracerProvider
    meter_provider: MeterProvider

    def shutdown(self) -> None:
        try:
            self.meter_provider.shutdown()
        finally:
            # A metric exporter failure must not leave the span processor and
            # its pending batch running. This is cleanup, not a delivery receipt.
            self.trace_provider.shutdown()


class _NoopProvider:
    def shutdown(self) -> None:
        pass


@dataclass(slots=True)
class NoopObservabilityRuntime:
    tracer: Tracer
    meter: Meter
    service_start_counter: Counter
    request_counter: Counter
    request_duration_ms: Histogram
    authorization_counter: Counter
    artifact_operation_counter: Counter
    artifact_operation_duration_ms: Histogram
    trace_provider: _NoopProvider
    meter_provider: _NoopProvider

    def shutdown(self) -> None:
        pass


def create_noop_observability() -> NoopObservabilityRuntime:
    meter = metrics.get_meter("gridcrew-noop")
    return NoopObservabilityRuntime(
        tracer=trace.get_tracer("gridcrew-noop"),
        meter=meter,
        service_start_counter=meter.create_counter("gridcrew.service.starts"),
        request_counter=meter.create_counter("gridcrew.http.server.requests"),
        request_duration_ms=meter.create_histogram("gridcrew.http.server.duration"),
        authorization_counter=meter.create_counter("gridcrew.authorization.decisions"),
        artifact_operation_counter=meter.create_counter("gridcrew.artifact.operations"),
        artifact_operation_duration_ms=meter.create_histogram(
            "gridcrew.artifact.operation.duration"
        ),
        trace_provider=_NoopProvider(),
        meter_provider=_NoopProvider(),
    )


def configure_observability(settings: Settings) -> ObservabilityRuntime:
    """Configure process-local JSON logs and OTLP exporters."""

    _configure_logging(settings.log_level)
    resource = Resource.create(
        {
            "service.name": settings.service_name,
            "deployment.environment.name": settings.env.value,
        }
    )
    local = local_otlp_binding()
    from gridcrew_observability.owned_runtime_binding import owned_telemetry_providers

    owned = owned_telemetry_providers(resource)
    if owned is None:
        trace_provider = (
            TracerProvider(resource=resource, sampler=ALWAYS_ON)
            if local is not None
            else TracerProvider(resource=resource)
        )
        destination: dict[str, Any] = {
            "endpoint": local.endpoint if local else settings.otel_exporter_otlp_endpoint,
            "insecure": True,
        }
        if local is not None:
            destination.update(
                headers=(("x-gridcrew-local-telemetry", local.token),),
                # The private loopback receiver must not use an ambient HTTP proxy.
                channel_options=(("grpc.enable_http_proxy", 0),),
                timeout=3,
            )
        trace_provider.add_span_processor(
            BatchSpanProcessor(PrivacySpanExporter(OTLPSpanExporter(**destination)))
        )
        trace.set_tracer_provider(trace_provider)

        metric_reader = PeriodicExportingMetricReader(
            PrivacyMetricExporter(OTLPMetricExporter(**destination)),
            export_interval_millis=30_000,
        )
        meter_provider = MeterProvider(resource=resource, metric_readers=[metric_reader])
    else:
        trace_provider, meter_provider = owned
        trace.set_tracer_provider(trace_provider)
    metrics.set_meter_provider(meter_provider)

    tracer = trace_provider.get_tracer("gridcrew")
    meter = meter_provider.get_meter("gridcrew")
    service_start_counter = meter.create_counter(
        "gridcrew.service.starts", unit="{start}", description="GridCrew service starts"
    )
    service_start_counter.add(1, {"gridcrew.service.name": settings.service_name})
    return ObservabilityRuntime(
        tracer=tracer,
        meter=meter,
        service_start_counter=service_start_counter,
        request_counter=meter.create_counter(
            "gridcrew.http.server.requests", unit="{request}", description="HTTP requests"
        ),
        request_duration_ms=meter.create_histogram(
            "gridcrew.http.server.duration", unit="ms", description="HTTP request duration"
        ),
        authorization_counter=meter.create_counter(
            "gridcrew.authorization.decisions",
            unit="{decision}",
            description="Authorization outcomes at the HTTP security boundary",
        ),
        artifact_operation_counter=meter.create_counter(
            "gridcrew.artifact.operations",
            unit="{operation}",
            description="Artifact operation outcomes",
        ),
        artifact_operation_duration_ms=meter.create_histogram(
            "gridcrew.artifact.operation.duration",
            unit="ms",
            description="Artifact operation duration",
        ),
        trace_provider=trace_provider,
        meter_provider=meter_provider,
    )


def _configure_logging(level: str) -> None:
    logging.basicConfig(stream=sys.stdout, level=level, format="%(message)s", force=True)
    # Uvicorn configures its own non-propagating handler before the application
    # lifespan. Cover existing server handlers too; the API entry points use the
    # same safe formatter from their very first Uvicorn logging configuration.
    for name in (None, "uvicorn", "uvicorn.error", "uvicorn.access"):
        for handler in logging.getLogger(name).handlers:
            handler.setFormatter(PrivacyLogFormatter())
    # An uncaught dependency error must still exit nonzero, without Python's
    # default hook printing its raw chained messages/stack or local credentials.
    sys.excepthook = safe_process_exception
    # HTTP client info/debug logs include raw OIDC URLs (state, nonce and
    # one-use session codes). Keep only their warnings; API logs use templates.
    for name in ("httpx", "httpx2", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            redact_log_event,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.getLevelName(level)),
        logger_factory=structlog.PrintLoggerFactory(file=sys.stdout),
        # A stopped runtime/capture must not leave module-level loggers bound
        # to its closed output stream when a runtime starts in the same process.
        cache_logger_on_first_use=False,
    )


def get_logger(name: str) -> Any:
    return structlog.get_logger(name)


def bind_context(**values: str) -> None:
    structlog.contextvars.bind_contextvars(**values)


def clear_context() -> None:
    structlog.contextvars.clear_contextvars()


def current_trace_id(fallback: str) -> str:
    span_context = trace.get_current_span().get_span_context()
    if not span_context.is_valid:
        return fallback
    return format(span_context.trace_id, "032x")
