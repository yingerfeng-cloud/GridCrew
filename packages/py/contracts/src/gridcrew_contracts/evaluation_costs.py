"""Historical cost sources. Estimates, reservations and confirmed charges remain distinct."""

from decimal import Decimal, localcontext
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, BeforeValidator, Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract, LogicalKey, PayloadReference
from gridcrew_contracts.evaluation_models import EvaluationCaseModelSources
from gridcrew_contracts.gateways import TokenUsage
from gridcrew_contracts.model_charges import CnyCharge as ChargeAmount
from gridcrew_contracts.model_charges import ModelBillingEntry

CnyCharge = Annotated[ChargeAmount, BeforeValidator(ModelBillingEntry.exact_money)]
CostAmount = Annotated[
    Decimal,
    BeforeValidator(ModelBillingEntry.exact_money),
    Field(ge=0, max_digits=50, decimal_places=8, allow_inf_nan=False),
]


class HistoricalBudgetAccount(FrozenContract):
    account_id: UUID
    kind: Literal["total", "daily", "round", "task"]
    bucket_key: Annotated[str, Field(min_length=1, max_length=128)]
    limit_cny: CnyCharge


class HistoricalModelCostAttempt(FrozenContract):
    attempt: Annotated[int, Field(strict=True, ge=1, le=6)]
    send_checksum: Checksum | None
    target_key: LogicalKey
    response_status: Literal["unsent", "unobserved", "transport_unknown", "response", "conflicting"]
    usage: TokenUsage
    price_evidence_id: UUID | None = None
    price_evidence_checksum: Checksum | None = None
    preparation_checksum: Checksum | None = None
    estimated_amount_cny: CostAmount | None = None
    estimate_reason: Annotated[str, Field(min_length=1, max_length=96)]
    estimate_basis: Literal["pinned_public_reference"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class HistoricalBillingEntry(FrozenContract):
    entry_key: Checksum
    attempt: Annotated[int, Field(strict=True, ge=1, le=6)]
    send_checksum: Checksum
    receipt_id: UUID
    receipt_checksum: Checksum
    provider_request_id_checksum: Checksum
    charged_at: AwareDatetime
    amount_cny: CnyCharge


class HistoricalModelCharge(FrozenContract):
    settlement_id: UUID
    evidence_id: UUID
    evidence_checksum: Checksum
    statement: PayloadReference
    kind: Literal["primary", "additional"]
    confirmed_at: AwareDatetime
    amount_cny: CnyCharge
    entries: tuple[HistoricalBillingEntry, ...] = Field(min_length=1, max_length=64)


class HistoricalModelTestCalculation(FrozenContract):
    profile: Literal["gridcrew.evaluation.test-cost-calculation.v1"] = (
        "gridcrew.evaluation.test-cost-calculation.v1"
    )
    settlement_id: UUID
    evidence_id: UUID
    evidence_checksum: Checksum
    closed_run_id: Annotated[str, Field(min_length=1, max_length=255)]
    closed_at: AwareDatetime
    amount_cny: CnyCharge
    basis: Literal["observed_totals_times_pinned_public_reference"] = (
        "observed_totals_times_pinned_public_reference"
    )
    actual_cost_status: Literal["unknown"] = "unknown"


class HistoricalModelCostCall(FrozenContract):
    call_id: UUID
    operation_id: UUID
    reservation_id: UUID
    reservation_state: Literal["held", "pending", "settled", "released"]
    reserved_amount_cny: CnyCharge
    accounts: tuple[HistoricalBudgetAccount, ...] = Field(min_length=4, max_length=4)
    attempts: tuple[HistoricalModelCostAttempt, ...] = Field(max_length=6)
    charges: tuple[HistoricalModelCharge, ...] = Field(max_length=64)
    unknown_sent_attempts: tuple[int, ...] = Field(max_length=6)
    actual_cost_status: Literal["recorded_complete", "verified_unsent", "unknown"]
    actual_amount_cny: CostAmount | None
    confirmed_subtotal_cny: CostAmount | None
    estimated_amount_cny: CostAmount | None
    test_calculation: HistoricalModelTestCalculation | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def exact_knowledge(self) -> Self:
        if (self.actual_cost_status == "unknown") != (self.actual_amount_cny is None):
            raise ValueError("Unknown actual cost cannot claim a zero or an estimate")
        if self.test_calculation is not None and (
            self.reservation_state != "settled"
            or self.test_calculation.amount_cny != self.estimated_amount_cny
        ):
            raise ValueError("Test calculation requires its exact settled usage/price basis")
        if self.actual_cost_status == "verified_unsent" and (
            self.actual_amount_cny != Decimal("0")
            or self.charges
            or self.unknown_sent_attempts
            or self.reservation_state != "released"
            or any(a.send_checksum is not None for a in self.attempts)
        ):
            raise ValueError("Unsent zero requires a distinct source, never an account bill")
        with localcontext() as precision:
            precision.prec = 60
            subtotal = (
                sum((c.amount_cny for c in self.charges), Decimal("0")) if self.charges else None
            )
        if self.confirmed_subtotal_cny != subtotal:
            raise ValueError("Confirmed cost subtotal must retain the exact actual statements")
        if self.actual_cost_status == "recorded_complete" and (
            not self.charges
            or self.reservation_state != "settled"
            or self.unknown_sent_attempts
            or self.actual_amount_cny != subtotal
        ):
            raise ValueError("Complete actual cost requires its settled, exact account statements")
        if len({a.account_id for a in self.accounts}) != 4 or {a.kind for a in self.accounts} != {
            "total",
            "daily",
            "round",
            "task",
        }:
            raise ValueError("Historical cost must retain all four original funding dimensions")
        return self


class EvaluationCaseCostSources(FrozenContract):
    models: EvaluationCaseModelSources
    calls: tuple[HistoricalModelCostCall, ...] = Field(max_length=6)
    verifier_checksum: Checksum
    sql_source_checksum: Checksum
    actual_amount_cny: CostAmount | None
    estimated_amount_cny: CostAmount | None
    currency: Literal["CNY"] = "CNY"
    actual_basis: Literal["verified_recorded_statements_or_proven_unsent_as_of_source"] = (
        "verified_recorded_statements_or_proven_unsent_as_of_source"
    )
    assessment: Literal["not_scored"] = "not_scored"
    test_calculated_amount_cny: CostAmount | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def original_calls(self) -> Self:
        if {c.call_id for c in self.calls} != {c.call_id for c in self.models.calls} or len(
            self.calls
        ) != len(self.models.calls):
            raise ValueError("Historical cost cannot omit or duplicate original calls")
        for amount, values in (
            (self.actual_amount_cny, tuple(c.actual_amount_cny for c in self.calls)),
            (self.estimated_amount_cny, tuple(c.estimated_amount_cny for c in self.calls)),
            (
                self.test_calculated_amount_cny,
                tuple(
                    c.test_calculation.amount_cny
                    if c.test_calculation is not None
                    else Decimal("0")
                    if c.actual_cost_status == "verified_unsent"
                    else None
                    for c in self.calls
                ),
            ),
        ):
            if amount is None:
                continue
            if not values or any(v is None for v in values) or self.models.unresolved_cognition:
                raise ValueError("Incomplete case costs cannot claim known totals")
            with localcontext() as precision:
                precision.prec = 60
                total = sum((v for v in values if v is not None), Decimal("0"))
            if amount != total:
                raise ValueError("Case costs must sum actual and estimated amounts separately")
        return self


class EvaluationCostRollup(FrozenContract):
    round_number: Annotated[int, Field(strict=True, ge=1, le=3)] | None
    known_actual_cases: Annotated[int, Field(strict=True, ge=0, le=180)]
    unknown_actual_cases: Annotated[int, Field(strict=True, ge=0, le=180)]
    confirmed_case_subtotal_cny: CostAmount | None
    actual_amount_cny: CostAmount | None
    estimated_amount_cny: CostAmount | None
    test_calculated_amount_cny: CostAmount | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class EvaluationRunCostSources(FrozenContract):
    run_id: UUID
    run_checksum: Checksum
    cases: tuple[EvaluationCaseCostSources, ...] = Field(min_length=180, max_length=180)
    rounds: tuple[EvaluationCostRollup, ...] = Field(min_length=3, max_length=3)
    total: EvaluationCostRollup
    verifier_checksum: Checksum
    scope: Literal["original_run_only_not_global_account_balances"] = (
        "original_run_only_not_global_account_balances"
    )
    assessment: Literal["not_scored"] = "not_scored"
