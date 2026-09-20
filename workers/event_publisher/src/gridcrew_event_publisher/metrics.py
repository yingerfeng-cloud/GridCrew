"""Low-cardinality technical event delivery metrics."""

from __future__ import annotations

from gridcrew_application import DeliveryRunResult, OutboxBacklog
from opentelemetry.metrics import Counter, Histogram, Meter, UpDownCounter


class EventPublisherMetrics:
    def __init__(self, meter: Meter) -> None:
        self._deliveries: Counter = meter.create_counter(
            "gridcrew.events.delivery.outcomes",
            unit="{event}",
            description="Technical event delivery outcomes",
        )
        self._failures: Counter = meter.create_counter(
            "gridcrew.events.delivery.failures",
            unit="{event}",
            description="Technical event delivery failures",
        )
        self._replays: Counter = meter.create_counter(
            "gridcrew.events.replays",
            unit="{event}",
            description="Controlled technical event replays",
        )
        self._duration: Histogram = meter.create_histogram(
            "gridcrew.events.delivery.duration",
            unit="ms",
            description="Technical event delivery batch duration",
        )
        self._backlog: UpDownCounter = meter.create_up_down_counter(
            "gridcrew.events.backlog",
            unit="{event}",
            description="Current technical event backlog by delivery state",
        )
        self._last_backlog = {"pending": 0, "leased": 0, "quarantined": 0}

    def record_run(self, result: DeliveryRunResult, duration_ms: float) -> None:
        outcomes = {
            "claimed": result.claimed,
            "delivered": result.delivered,
            "retried": result.retried,
            "quarantined": result.quarantined,
        }
        for outcome, count in outcomes.items():
            if count:
                self._deliveries.add(count, {"outcome": outcome})
        failures = result.retried + result.quarantined
        if failures:
            self._failures.add(failures, {"outcome": "consumer_failure"})
        self._duration.record(duration_ms, {"outcome": "completed"})

    def record_publisher_failure(self, duration_ms: float) -> None:
        self._failures.add(1, {"outcome": "publisher_failure"})
        self._duration.record(duration_ms, {"outcome": "failed"})

    def record_backlog(self, snapshot: OutboxBacklog) -> None:
        current = {
            "pending": snapshot.pending,
            "leased": snapshot.leased,
            "quarantined": snapshot.quarantined,
        }
        for status, count in current.items():
            delta = count - self._last_backlog[status]
            if delta:
                self._backlog.add(delta, {"status": status})
        self._last_backlog = current

    def record_replay(self) -> None:
        self._replays.add(1, {"outcome": "accepted"})
