"""Finite, best-effort budget diagnostics; persistent facts remain authoritative."""

from decimal import Decimal
from typing import Literal

from opentelemetry.metrics import Meter
from opentelemetry.trace import SpanKind, Status, StatusCode, Tracer

from gridcrew_observability.runtime import get_logger

ACCOUNT_KINDS = frozenset({"total", "daily", "round", "task"})
SETTLEMENT_KINDS = frozenset({"primary", "additional"})
logger = get_logger(__name__)


class ModelBudgetTelemetry:
    def __init__(self, tracer: Tracer, meter: Meter) -> None:
        self._tracer = tracer
        self._refusals = meter.create_counter("gridcrew.model.budget.refusals", unit="{attempt}")
        self._settlements = meter.create_counter(
            "gridcrew.model.budget.settlements", unit="{settlement}"
        )
        self._confirmed = meter.create_counter(
            "gridcrew.model.confirmed.cost",
            description="Confirmed CNY charges observed after commit; not a billing ledger total",
        )

    def refused(self, account_kind: Literal["total", "daily", "round", "task"]) -> None:
        if account_kind not in ACCOUNT_KINDS:
            return
        try:
            with self._tracer.start_as_current_span(
                "gridcrew.model.budget.refused",
                kind=SpanKind.INTERNAL,
                attributes={"gridcrew.model.budget.account_kind": account_kind},
                record_exception=False,
                set_status_on_exception=False,
            ) as span:
                span.set_status(Status(StatusCode.ERROR))
                self._refusals.add(1, {"account_kind": account_kind})
        except Exception:
            logger.warning("model_budget_observation_unavailable")

    def settled(
        self, settlement_kind: Literal["primary", "additional"], amount_cny: Decimal
    ) -> None:
        if (
            settlement_kind not in SETTLEMENT_KINDS
            or not isinstance(amount_cny, Decimal)
            or not amount_cny.is_finite()
            or not Decimal(0) <= amount_cny <= Decimal("1e30")
        ):
            return
        try:
            with self._tracer.start_as_current_span(
                "gridcrew.model.budget.settled",
                kind=SpanKind.INTERNAL,
                attributes={"gridcrew.model.budget.settlement_kind": settlement_kind},
                record_exception=False,
                set_status_on_exception=False,
            ):
                labels = {"settlement_kind": settlement_kind, "currency": "CNY"}
                # Metrics use the SDK's floating representation. Exact accounting,
                # complete totals and recovery continue to use Decimal SQL facts.
                self._confirmed.add(float(amount_cny), labels)
                self._settlements.add(1, labels)
        except Exception:
            logger.warning("model_budget_observation_unavailable")
