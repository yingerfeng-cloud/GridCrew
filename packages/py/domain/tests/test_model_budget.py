"""Exact accounting math, not database concurrency or a real provider billing proof."""

from decimal import Decimal, localcontext
from typing import cast

import pytest
from gridcrew_domain.model_budget import BudgetBalance, BudgetExhausted, money


@pytest.mark.parametrize(
    "invalid",
    [True, 0.1, "1", Decimal("NaN"), Decimal("Infinity"), Decimal("-1"), Decimal("0.000000001")],
)
def test_money_rejects_lossy_or_non_decimal_amounts(invalid: object) -> None:
    with pytest.raises(ValueError):
        money(cast(Decimal, invalid))


def test_unknown_charge_stays_held_until_known_and_overrun_remains_visible() -> None:
    pending = BudgetBalance(Decimal("1")).reserve(Decimal("0.8"))
    assert pending.available == Decimal("0.2")
    with pytest.raises(BudgetExhausted):
        pending.reserve(Decimal("0.3"))
    actual = pending.settle(Decimal("0.8"), Decimal("1.2"))
    assert actual.held == 0 and actual.settled == Decimal("1.2")
    assert actual.available == Decimal("-0.2")
    with pytest.raises(BudgetExhausted):
        actual.reserve(Decimal("0.000001"))


def test_micro_charge_and_additional_billing_never_round_to_zero() -> None:
    value = BudgetBalance(Decimal("1")).reserve(Decimal("0.000001"))
    assert value.available == Decimal("0.999999")
    value = value.settle(Decimal("0.000001"), Decimal("0.00000001"))
    value = value.settle(Decimal("0"), Decimal("0.00000002"))
    assert value.available == Decimal("0.99999997")


def test_accounting_precision_does_not_depend_on_callers_decimal_context() -> None:
    with localcontext() as context:
        context.prec = 6
        value = BudgetBalance(Decimal("500"), Decimal("0.12345678"), Decimal("0.00000001"))
        assert value.available == Decimal("499.87654321")
        assert value.settle(Decimal("0.12345678"), Decimal("0.00000002")).settled == Decimal(
            "0.00000003"
        )


def test_settlement_cannot_release_another_calls_hold() -> None:
    value = BudgetBalance(Decimal("1")).reserve(Decimal("0.2"))
    with pytest.raises(ValueError):
        value.settle(Decimal("0.3"), Decimal("0"))
    assert value.release_unsent(Decimal("0.2")).available == Decimal("1")
