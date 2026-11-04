"""Finite physical-exchange observations; never billing, admission or execution authority."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from decimal import Decimal
from math import isfinite
from time import monotonic
from typing import Literal

from opentelemetry import trace
from opentelemetry.metrics import Meter
from opentelemetry.sdk.trace import Span as RecordingSpan
from opentelemetry.trace import Span, SpanKind, Status, StatusCode, Tracer

from gridcrew_observability.privacy import safe_attributes
from gridcrew_observability.runtime import get_logger

ModelProvider = Literal["bailian", "ark", "openai"]
ExchangeOutcome = Literal[
    "received",
    "rate_limited",
    "http_error",
    "invalid_response",
    "unknown",
    "cancelled",
    "interrupted",
]
TokenKind = Literal["input", "output", "cached_input", "reasoning_output"]
MODEL_PROVIDERS = frozenset({"bailian", "ark", "openai"})
EXCHANGE_OUTCOMES = frozenset(
    {
        "received",
        "rate_limited",
        "http_error",
        "invalid_response",
        "unknown",
        "cancelled",
        "interrupted",
    }
)
TOKEN_KINDS: tuple[TokenKind, ...] = ("input", "output", "cached_input", "reasoning_output")
logger = get_logger(__name__)


def observe_model_timeout(
    kind: str,
    phase: str,
    window_seconds: float,
    connect_cap_seconds: float,
    elapsed_seconds: float,
) -> None:
    """Attach bounded local facts to the existing exchange span; never affect a send."""
    try:
        if kind not in {"connect", "pool", "read", "write", "overall", "other"} or phase not in {
            "initializing",
            "request",
            "headers",
            "body",
        }:
            return
        numbers = (window_seconds, connect_cap_seconds, elapsed_seconds)
        if any(type(value) not in {int, float} or not isfinite(value) for value in numbers):
            return
        if not (
            0 < window_seconds <= 60
            and 0 < connect_cap_seconds <= min(15, window_seconds)
            and 0 <= elapsed_seconds <= 1e12
        ):
            return
        span = trace.get_current_span()
        if not isinstance(span, RecordingSpan) or not span.is_recording():
            return
        if span.name != "gridcrew.model.exchange":
            return
        span.set_attributes(
            safe_attributes(
                {
                    "gridcrew.model.timeout.kind": kind,
                    "gridcrew.model.timeout.phase": phase,
                    "gridcrew.model.timeout.window_seconds": window_seconds,
                    "gridcrew.model.timeout.connect_cap_seconds": connect_cap_seconds,
                    "gridcrew.model.timeout.elapsed_seconds": elapsed_seconds,
                }
            )
        )
    except BaseException:
        # Even cancellation-shaped observer faults cannot replace the original result.
        return


@dataclass(slots=True)
class ModelExchangeObservation:
    outcome: ExchangeOutcome = "interrupted"
    tokens: dict[TokenKind, int | None] = field(default_factory=dict)
    cost_status: Literal["actual", "estimated", "unknown"] = "unknown"
    currency: Literal["CNY", "USD"] | None = None
    amount: Decimal | None = None

    def result(
        self,
        outcome: ExchangeOutcome,
        tokens: Mapping[TokenKind, int | None],
        *,
        cost_status: Literal["actual", "estimated", "unknown"],
        currency: Literal["CNY", "USD"] | None,
        amount: Decimal | None,
    ) -> None:
        if outcome not in EXCHANGE_OUTCOMES:
            raise ValueError("Unknown finite model observation outcome")
        self.outcome = outcome
        self.tokens = {
            kind: value if type(value) is int and 0 <= value <= 1_000_000_000 else None
            for kind in TOKEN_KINDS
            for value in (tokens.get(kind),)
        }
        if (
            cost_status in {"actual", "estimated"}
            and currency in {"CNY", "USD"}
            and isinstance(amount, Decimal)
            and amount.is_finite()
            and Decimal(0) <= amount <= Decimal("1000000000000")
        ):
            self.cost_status, self.currency, self.amount = cost_status, currency, amount


class ModelTelemetry:
    def __init__(self, tracer: Tracer, meter: Meter) -> None:
        self._tracer = tracer
        self._attempts = meter.create_counter("gridcrew.model.exchange.attempts", unit="{attempt}")
        self._duration = meter.create_histogram("gridcrew.model.exchange.duration", unit="s")
        self._tokens = meter.create_histogram("gridcrew.model.reported.tokens", unit="{token}")
        self._usage_unknown = meter.create_counter("gridcrew.model.usage.unknown", unit="{field}")
        self._cost = meter.create_histogram("gridcrew.model.reported.cost")
        self._cost_unknown = meter.create_counter("gridcrew.model.cost.unknown", unit="{exchange}")

    @contextmanager
    def observe(
        self, provider: ModelProvider, references: dict[str, str], attempt: int
    ) -> Iterator[ModelExchangeObservation]:
        if provider not in MODEL_PROVIDERS or type(attempt) is not int or not 1 <= attempt <= 6:
            raise ValueError("Finite model observation identity required")
        observation = ModelExchangeObservation()
        started = monotonic()
        with self._tracer.start_as_current_span(
            "gridcrew.model.exchange",
            kind=SpanKind.CLIENT,
            attributes={
                **safe_attributes(references),
                "gridcrew.model.provider": provider,
                "gridcrew.model.attempt": attempt,
            },
            record_exception=False,
            set_status_on_exception=False,
        ) as span:
            try:
                yield observation
            finally:
                self._finish(span, provider, observation, max(0.0, monotonic() - started))

    def _finish(
        self,
        span: Span,
        provider: ModelProvider,
        observation: ModelExchangeObservation,
        elapsed: float,
    ) -> None:
        outcome = observation.outcome
        span.set_attribute("gridcrew.model.outcome", outcome)
        if outcome != "received":
            span.set_status(Status(StatusCode.ERROR))
        try:
            labels = {"provider": provider, "outcome": outcome}
            self._attempts.add(1, labels)
            self._duration.record(elapsed, labels)
            for kind in TOKEN_KINDS:
                value = observation.tokens.get(kind)
                token_labels = {"provider": provider, "token_kind": kind}
                if value is None:
                    self._usage_unknown.add(1, token_labels)
                else:
                    self._tokens.record(value, token_labels)
            if observation.amount is None or observation.currency is None:
                self._cost_unknown.add(1, {"provider": provider})
            else:
                self._cost.record(
                    float(observation.amount),
                    {
                        "provider": provider,
                        "cost_status": observation.cost_status,
                        "currency": observation.currency,
                    },
                )
        except Exception:
            logger.warning("model_metric_observation_unavailable")
