"""Pure timing facts from bounded transport observations, without scheduling or sending."""

from datetime import UTC, datetime, timedelta
from email.utils import format_datetime, parsedate_to_datetime

from gridcrew_contracts.model_observations import ModelWireContext


def canonical_retry_after(value: str) -> str | None:
    """Keep only a numeric/date header fact, never arbitrary upstream header text."""
    raw = value.strip()
    if not raw or len(raw) > 128 or not raw.isascii() or not raw.isprintable():
        return None
    if raw.isdecimal():
        return str(int(raw))
    try:
        instant = parsedate_to_datetime(raw)
        if instant.tzinfo is None or instant.utcoffset() is None:
            return None
        return format_datetime(instant.astimezone(UTC), usegmt=True)
    except (ValueError, TypeError, OverflowError):
        return None


def model_retry_not_before(context: ModelWireContext) -> datetime | None:
    received = context.received_at
    if received is None:
        return None
    hint = context.retry_hint
    if hint is None:
        return received
    if hint.status == "invalid":
        return None
    # One bounded backoff, with stable per-call jitter, survives Activity retry.
    minimum = received + timedelta(milliseconds=1000 + context.send.call_id.int % 1000)
    if hint.status == "absent":
        return minimum if minimum < context.request.deadline else None
    assert hint.value is not None
    raw = canonical_retry_after(hint.value)
    if raw is None:
        return None
    try:
        if raw and raw.isascii() and raw.isdecimal():
            not_before = received + timedelta(seconds=int(raw))
        else:
            not_before = parsedate_to_datetime(raw)
            if not_before.tzinfo is None or not_before.utcoffset() is None:
                return None
            not_before = not_before.astimezone(UTC)
        not_before = max(minimum, not_before)
    except (ValueError, TypeError, OverflowError):
        return None
    return not_before if not_before < context.request.deadline else None
