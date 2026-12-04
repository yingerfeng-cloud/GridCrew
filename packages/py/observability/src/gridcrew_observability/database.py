"""Aggregate cursor SQL timings on the current span without SQL or query attributes."""

from __future__ import annotations

import math
from threading import Lock

from opentelemetry import trace
from opentelemetry.sdk.trace import Span

# One fixed-size update; no retained spans, statement keys, or per-query records.
_UPDATE = Lock()


def observe_sql_execution(duration_seconds: float, failed: bool) -> None:
    """Observe completed cursor execution only; never create a span or raise to SQL."""
    try:
        if (
            type(duration_seconds) not in {int, float}
            or not math.isfinite(duration_seconds)
            or duration_seconds < 0
            or type(failed) is not bool
        ):
            return
        elapsed_ms = duration_seconds * 1000
        if not math.isfinite(elapsed_ms):
            return
        span = trace.get_current_span()
        if not isinstance(span, Span) or not span.is_recording():
            return
        with _UPDATE:
            attributes = span.attributes or {}
            count = attributes.get("gridcrew.sql.count", 0)
            failures = attributes.get("gridcrew.sql.failures", 0)
            total = attributes.get("gridcrew.sql.duration_ms", 0.0)
            maximum = attributes.get("gridcrew.sql.max_duration_ms", 0.0)
            if (
                type(count) is not int
                or type(failures) is not int
                or not isinstance(total, (int, float))
                or not isinstance(maximum, (int, float))
                or type(total) is bool
                or type(maximum) is bool
                or count < 0
                or failures < 0
                or total < 0
                or maximum < 0
                or not math.isfinite(total + elapsed_ms)
                or not math.isfinite(maximum)
            ):
                return
            span.set_attributes(
                {
                    "gridcrew.sql.count": count + 1,
                    "gridcrew.sql.duration_ms": total + elapsed_ms,
                    "gridcrew.sql.max_duration_ms": max(maximum, elapsed_ms),
                    "gridcrew.sql.failures": failures + int(failed),
                }
            )
    except BaseException:
        # This optional observer cannot change the original SQL result, error,
        # cancellation, or transaction outcome, including during telemetry shutdown.
        return
