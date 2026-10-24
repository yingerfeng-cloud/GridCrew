"""Exact CNY bookkeeping; these facts never authorize model I/O or Task transitions."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, localcontext
from types import MappingProxyType

QUANTUM = Decimal("0.00000001")
MAX_AMOUNT = Decimal("999999999999999999999999999999.99999999")
CEILINGS = MappingProxyType(
    {
        "total": Decimal("500"),
        "daily": Decimal("100"),
        "round": Decimal("30"),
        "task": Decimal("1"),
    }
)


class BudgetExhausted(ValueError):
    pass


def money(value: Decimal) -> Decimal:
    if type(value) is not Decimal or not value.is_finite() or value < 0 or value > MAX_AMOUNT:
        raise ValueError("CNY requires a finite nonnegative Decimal with at most eight decimals")
    with localcontext() as context:
        context.prec = 50
        normalized = value.quantize(QUANTUM)
    if normalized != value:
        raise ValueError("CNY cannot discard fractional charges")
    return normalized


def _add(left: Decimal, right: Decimal) -> Decimal:
    with localcontext() as context:
        context.prec = 50
        return left + right


@dataclass(frozen=True, slots=True)
class BudgetBalance:
    limit: Decimal
    held: Decimal = Decimal("0")
    settled: Decimal = Decimal("0")

    def __post_init__(self) -> None:
        for value in (self.limit, self.held, self.settled):
            money(value)
        if self.limit == 0:
            raise ValueError("budget limit must be positive")

    @property
    def available(self) -> Decimal:
        return _add(_add(self.limit, self.held.copy_negate()), self.settled.copy_negate())

    def reserve(self, amount: Decimal) -> BudgetBalance:
        money(amount)
        if amount == 0:
            raise ValueError("reservation must be positive")
        if amount > self.available:
            raise BudgetExhausted("budget exhausted")
        return BudgetBalance(self.limit, _add(self.held, amount), self.settled)

    def settle(self, held_amount: Decimal, actual_amount: Decimal) -> BudgetBalance:
        money(held_amount)
        money(actual_amount)
        if held_amount > self.held:
            raise ValueError("settlement exceeds held balance")
        # A verified overrun must remain visible and prevent the next reservation.
        return BudgetBalance(
            self.limit,
            _add(self.held, held_amount.copy_negate()),
            _add(self.settled, actual_amount),
        )

    def release_unsent(self, amount: Decimal) -> BudgetBalance:
        return self.settle(amount, Decimal("0"))

    def replace_calculation(self, calculated: Decimal, actual: Decimal) -> BudgetBalance:
        """Replace the budget basis once; both source records remain immutable."""
        money(calculated)
        money(actual)
        if calculated > self.settled:
            raise ValueError("calculated amount exceeds settled balance")
        return BudgetBalance(
            self.limit, self.held, _add(_add(self.settled, calculated.copy_negate()), actual)
        )
