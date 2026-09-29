"""Finite operation spans and attempt metrics; bodies/errors are never exported."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from time import monotonic

from opentelemetry.metrics import Meter
from opentelemetry.trace import Span, Status, StatusCode, Tracer

from gridcrew_observability.runtime import get_logger

logger = get_logger(__name__)


class ActivityObservation:
    def __init__(self, span: Span) -> None:
        self._span = span

    def references(self, references: dict[str, str]) -> None:
        for name, value in references.items():
            self._span.set_attribute(name, value)


class ActivityTelemetry:
    def __init__(self, tracer: Tracer, meter: Meter) -> None:
        self._tracer = tracer
        self._attempts = meter.create_counter("gridcrew.activity.attempts", unit="{attempt}")
        self._retries = meter.create_counter("gridcrew.activity.retries", unit="{attempt}")
        self._duration = meter.create_histogram("gridcrew.activity.duration", unit="s")

    @contextmanager
    def observe(
        self, operation: str, references: dict[str, str], attempt: int
    ) -> Iterator[ActivityObservation]:
        started = monotonic()
        outcome = "completed"
        with self._tracer.start_as_current_span(
            f"gridcrew.activity.{operation}",
            attributes={**references, "gridcrew.activity.attempt": attempt},
            record_exception=False,
            set_status_on_exception=False,
        ) as span:
            try:
                yield ActivityObservation(span)
            except asyncio.CancelledError:
                outcome = "cancelled"
                span.set_status(Status(StatusCode.ERROR))
                raise
            except BaseException:
                outcome = "failed"
                span.set_status(Status(StatusCode.ERROR))
                raise
            finally:
                span.set_attribute("gridcrew.activity.outcome", outcome)
                labels = {"operation": operation, "outcome": outcome}
                try:
                    self._attempts.add(1, labels)
                    self._duration.record(max(0.0, monotonic() - started), labels)
                    if attempt > 1:
                        self._retries.add(1, {"operation": operation})
                except Exception:
                    # Missing observations remain missing. A metric adapter
                    # failure cannot mask the actual Activity return/exception
                    # or manufacture another attempt or business transition.
                    logger.warning("activity_metric_observation_unavailable", operation=operation)
