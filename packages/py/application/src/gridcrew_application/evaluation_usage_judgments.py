"""Versioned test-budget observations; retained exposure is never a measured charge."""

from dataclasses import dataclass
from decimal import Decimal, localcontext

from gridcrew_contracts.evaluation_adjudications import JudgmentStatus
from gridcrew_contracts.evaluation_costs import EvaluationCaseCostSources
from gridcrew_contracts.evaluation_models import HistoricalModelAttempt
from gridcrew_domain.model_budget import CEILINGS


def known_provider_nonacceptance(attempt: HistoricalModelAttempt) -> bool:
    """Only independently classified original raw rejections exempt missing usage.

    This permits no inference of zero tokens or zero billing. A timeout, a general
    HTTP error or a caller-provided error category is insufficient.
    """
    return (
        attempt.state == "received"
        and attempt.observation_status == "response"
        and attempt.usage.input_tokens is None
        and attempt.usage.output_tokens is None
        and attempt.usage.cached_input_tokens is None
        and attempt.usage.reasoning_output_tokens is None
        and bool(attempt.observations)
        and all(
            o.provider_nonacceptance == "raw_provider_rejection"
            and o.outcome == "failed"
            and o.error is not None
            and o.error.category == "transient_dependency"
            and o.usage == attempt.usage
            for o in attempt.observations
        )
    )


@dataclass(frozen=True, slots=True)
class TestBudgetControl:
    exposure_ceiling_cny: Decimal | None
    retained_unknown_cost_calls: int
    status: JudgmentStatus


def exposure_budget_status(amounts: tuple[Decimal | None, ...], ceiling: Decimal) -> JudgmentStatus:
    with localcontext() as precision:
        precision.prec = 64
        lower = sum((v for v in amounts if v is not None), Decimal("0"))
    if lower > ceiling:
        return "failed"
    return "unknown" if any(v is None for v in amounts) else "passed"


def test_budget_control(costs: EvaluationCaseCostSources) -> TestBudgetControl:
    """Observe the independently read one-ledger facts, without settling any funds."""
    amounts: list[Decimal | None] = []
    held, failed, unknown = 0, False, False
    for call in costs.calls:
        calculated = call.test_calculation
        actual, subtotal = call.actual_amount_cny, call.confirmed_subtotal_cny
        failed |= any(a.limit_cny > CEILINGS[a.kind] for a in call.accounts)
        if calculated is not None and actual is not None and actual > calculated.amount_cny:
            # The proposed policy stops on any proven positive billing discrepancy,
            # even while the absolute Task ceiling has not yet been reached.
            failed = True
        if call.reservation_state in {"held", "pending"}:
            held += 1
            amount = max(call.reserved_amount_cny, subtotal or Decimal("0"))
            original = next(c for c in costs.models.calls if c.call_id == call.call_id)
            sent = [a for a in original.attempts if a.send_checksum is not None]
            unknown |= not sent
            for attempt in sent:
                if known_provider_nonacceptance(attempt):
                    continue
                estimate = next((a for a in call.attempts if a.attempt == attempt.number), None)
                unknown |= (
                    attempt.state != "received"
                    or attempt.observation_status != "response"
                    or attempt.usage.input_tokens is None
                    or attempt.usage.output_tokens is None
                    or estimate is None
                    or estimate.usage != attempt.usage
                    or estimate.send_checksum != attempt.send_checksum
                    or estimate.estimated_amount_cny is None
                    or estimate.estimate_basis != "pinned_public_reference"
                )
        elif call.actual_cost_status == "verified_unsent":
            amount = Decimal("0")
        elif call.reservation_state == "settled" and (calculated is not None or actual is not None):
            amount = max(
                calculated.amount_cny if calculated is not None else Decimal("0"),
                actual if actual is not None else Decimal("0"),
            )
        else:
            amount = None
        amounts.append(amount)
    if costs.models.unresolved_cognition:
        amounts.append(None)
    values = tuple(amounts)
    with localcontext() as precision:
        precision.prec = 64
        exposure = (
            None
            if any(v is None for v in values)
            else sum((v for v in values if v is not None), Decimal("0"))
        )
    return TestBudgetControl(
        exposure_ceiling_cny=exposure,
        retained_unknown_cost_calls=held,
        status="failed"
        if failed or exposure_budget_status(values, Decimal("1")) == "failed"
        else "unknown"
        if unknown
        else exposure_budget_status(values, Decimal("1")),
    )
