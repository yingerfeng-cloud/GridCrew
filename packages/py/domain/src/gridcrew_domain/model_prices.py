"""Conservative exact-Decimal reservations; a confirmed quote is not an actual charge."""

from decimal import ROUND_CEILING, Decimal, localcontext

from gridcrew_domain.model_budget import QUANTUM, money


def estimate_observed_usage(
    *,
    input_tokens: int,
    output_tokens: int,
    input_rate: Decimal,
    output_rate: Decimal,
) -> Decimal:
    """No discounts, exact arithmetic, rounded upward; this is never an account bill."""
    if (
        any(type(v) is not int or v < 0 for v in (input_tokens, output_tokens))
        or input_tokens > 8000
        or output_tokens > 2000
        or any(
            type(v) is not Decimal or not v.is_finite() or v <= 0 for v in (input_rate, output_rate)
        )
    ):
        raise ValueError("usage estimate requires bounded known totals and positive exact rates")
    with localcontext() as precision:
        precision.prec = 50
        amount = (
            (Decimal(input_tokens) * input_rate + Decimal(output_tokens) * output_rate)
            / Decimal(1000000)
        ).quantize(QUANTUM, rounding=ROUND_CEILING)
    return money(amount)


def quote_reservation(
    *,
    input_tokens: int,
    output_tokens: int,
    attempts: int,
    input_rate: Decimal,
    output_rate: Decimal,
) -> Decimal:
    if (
        any(type(v) is not int or v < 1 for v in (input_tokens, output_tokens, attempts))
        or input_tokens > 8000
        or output_tokens > 2000
        or attempts > 6
        or any(
            type(v) is not Decimal or not v.is_finite() or v <= 0 for v in (input_rate, output_rate)
        )
    ):
        raise ValueError(
            "reservation requires approved token/attempt caps and positive known rates"
        )
    with localcontext() as precision:
        precision.prec = 50
        amount = (
            (Decimal(input_tokens) * input_rate + Decimal(output_tokens) * output_rate)
            * Decimal(attempts)
            / Decimal(1000000)
        ).quantize(QUANTUM, rounding=ROUND_CEILING)
    return money(amount)
