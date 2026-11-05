"""Reservation arithmetic with synthetic rates, not real account prices."""

from decimal import Decimal

import pytest
from gridcrew_domain.model_prices import quote_reservation


def test_reserves_all_attempts_with_exact_decimal_and_rounds_up_small_amounts() -> None:
    assert quote_reservation(
        input_tokens=8000,
        output_tokens=2000,
        attempts=6,
        input_rate=Decimal("1"),
        output_rate=Decimal("2"),
    ) == Decimal("0.07200000")
    assert quote_reservation(
        input_tokens=1,
        output_tokens=1,
        attempts=1,
        input_rate=Decimal("0.00000001"),
        output_rate=Decimal("0.00000001"),
    ) == Decimal("0.00000001")


@pytest.mark.parametrize(
    "field,value",
    [
        ("input_tokens", True),
        ("input_tokens", 8001),
        ("output_tokens", 4097),
        ("attempts", 7),
        ("attempts", 0),
        ("input_rate", Decimal("0")),
        ("output_rate", Decimal("NaN")),
        ("input_rate", 0.2),
    ],
)
def test_unknown_unbounded_or_coerced_quote_inputs_cannot_fund_calls(
    field: str, value: object
) -> None:
    values = dict(
        input_tokens=8000,
        output_tokens=2000,
        attempts=6,
        input_rate=Decimal("1"),
        output_rate=Decimal("2"),
    )
    with pytest.raises(ValueError):
        quote_reservation(**{**values, field: value})  # type: ignore[arg-type]
