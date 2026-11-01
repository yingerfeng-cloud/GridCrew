"""Explicit single-process M3 audited providers; never selected by user configuration."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider

from gridcrew_observability.export_binding import local_otlp_binding
from gridcrew_observability.metric_privacy import PrivacyMetricExporter
from gridcrew_observability.privacy_otlp import (
    AuditedOTLPMetricExporter,
    AuditedOTLPSpanExporter,
    AuditedPeriodicExportingMetricReader,
    OtlpWindowLedger,
    local_trace_provider,
)


class _OwnedMeterProvider(MeterProvider):
    def __init__(self, resource: Resource, reader: AuditedPeriodicExportingMetricReader) -> None:
        self._owned_reader = reader
        self._owned_shutdown = False
        super().__init__(resource=resource, metric_readers=[reader], shutdown_on_exit=False)

    def shutdown(self, timeout_millis: float = 30000) -> None:
        if self._owned_shutdown:
            return
        self._owned_shutdown = True
        try:
            if self._owned_reader.force_flush(timeout_millis=timeout_millis) is not True:
                raise RuntimeError("Actual owned metric reader force-flush failed")
        finally:
            # An unsuccessful flush still performs the SDK's real callback/thread drain.
            super().shutdown(timeout_millis=timeout_millis)


@dataclass(slots=True)
class OwnedTelemetryConfiguration:
    ledger: OtlpWindowLedger
    _providers: tuple[TracerProvider, MeterProvider] | None = field(default=None, init=False)

    def providers(self, resource: Resource) -> tuple[TracerProvider, MeterProvider]:
        if type(self.ledger) is not OtlpWindowLedger or self.ledger.window is None:
            raise ValueError("Actual open owned OTLP ledger required before runtime construction")
        if self._providers is not None:
            raise ValueError("One original runtime/provider pair per owned process required")
        local = local_otlp_binding()
        if local is None:
            raise ValueError("Original private local receiver binding required")
        trace = local_trace_provider(
            AuditedOTLPSpanExporter(self.ledger, endpoint=local.endpoint, token=local.token),
            self.ledger,
            resource,
        )
        try:
            reader = AuditedPeriodicExportingMetricReader(
                PrivacyMetricExporter(
                    AuditedOTLPMetricExporter(
                        self.ledger, endpoint=local.endpoint, token=local.token
                    )
                ),
                self.ledger,
                enabled=True,
                export_interval_millis=30000,
            )
            meter = _OwnedMeterProvider(resource, reader)
        except BaseException:
            trace.shutdown()
            raise
        self._providers = trace, meter
        return self._providers


_configuration: ContextVar[OwnedTelemetryConfiguration | None] = ContextVar(
    "gridcrew_owned_m3_telemetry_configuration", default=None
)
_worker_opening: ContextVar[Callable[[], Awaitable[None]] | None] = ContextVar(
    "gridcrew_owned_m3_worker_source_opening", default=None
)


@contextmanager
def install_owned_worker_opening(callback: Callable[[], Awaitable[None]]) -> Iterator[None]:
    """Private startup composition only; no Settings, request or execution permit."""
    if not callable(callback) or _worker_opening.get() is not None:
        raise ValueError("One original owned Worker source opening required")
    token = _worker_opening.set(callback)
    try:
        yield
    finally:
        _worker_opening.reset(token)


async def open_owned_worker_sources() -> None:
    """Called inside existing managed try, before health server or poll tasks start."""
    callback = _worker_opening.get()
    if callback is not None:
        await callback()


@contextmanager
def install_owned_telemetry(value: OwnedTelemetryConfiguration) -> Iterator[None]:
    if type(value) is not OwnedTelemetryConfiguration or _configuration.get() is not None:
        raise ValueError("One explicit original owned telemetry configuration required")
    token = _configuration.set(value)
    try:
        yield
    finally:
        _configuration.reset(token)


def owned_telemetry_providers(resource: Resource) -> tuple[TracerProvider, MeterProvider] | None:
    value = _configuration.get()
    return value.providers(resource) if value is not None else None
