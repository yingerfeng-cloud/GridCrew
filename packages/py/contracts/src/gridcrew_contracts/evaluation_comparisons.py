"""Source-authorized version comparisons; descriptive results are not publication permits."""

from decimal import Decimal
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract
from gridcrew_contracts.evaluation import CaseId, PositionKey
from gridcrew_contracts.evaluation_adjudications import (
    AssertionKey,
    EvaluationRoundJudgment,
    JudgmentStatus,
)
from gridcrew_contracts.evaluation_results import EvaluationResultReceipt

MoneyDelta = Annotated[Decimal, Field(max_digits=51, decimal_places=8, allow_inf_nan=False)]
Round = Annotated[int, Field(strict=True, ge=1, le=3)]
ComparisonStatus = Literal[
    "hard_regression", "candidate_failed", "unknown", "no_observed_regression"
]


class EvaluationComparisonSide(FrozenContract):
    release_version: Annotated[int, Field(strict=True, ge=1)]
    receipt: EvaluationResultReceipt
    freshness: Literal["same_as_current_sources", "changed_since_collection"]


class EvaluationCaseComparison(FrozenContract):
    round_number: Round
    case_id: CaseId
    baseline_task_id: UUID
    candidate_task_id: UUID
    baseline_status: JudgmentStatus
    candidate_status: JudgmentStatus
    baseline_hard_status: JudgmentStatus
    candidate_hard_status: JudgmentStatus
    new_failed_assertions: tuple[AssertionKey, ...] = Field(max_length=16)
    hard_regressions: tuple[AssertionKey, ...] = Field(max_length=16)
    became_unknown: tuple[AssertionKey, ...] = Field(max_length=16)


class EvaluationRoundComparison(FrozenContract):
    round_number: Round
    baseline: EvaluationRoundJudgment
    candidate: EvaluationRoundJudgment
    actual_cost_delta_cny: MoneyDelta | None
    estimated_cost_delta_cny: MoneyDelta | None
    decision_p95_delta_ns: int | None
    normal_case_p95_delta_ns: int | None

    @model_validator(mode="after")
    def same_round(self) -> Self:
        if self.baseline.round_number != self.round_number or (
            self.candidate.round_number != self.round_number
        ):
            raise ValueError("Comparison must preserve both original complete rounds")
        return self


class EvaluationComparisonView(FrozenContract):
    employee_id: UUID
    position_key: PositionKey
    baseline: EvaluationComparisonSide
    candidate: EvaluationComparisonSide
    dataset_equivalence_checksum: Checksum
    suite_equivalence_checksum: Checksum
    input_equivalence_checksum: Checksum
    rules_checksum: Checksum
    cases: tuple[EvaluationCaseComparison, ...] = Field(min_length=180, max_length=180)
    rounds: tuple[EvaluationRoundComparison, ...] = Field(min_length=3, max_length=3)
    new_failed_cases: Annotated[int, Field(strict=True, ge=0, le=180)]
    hard_regression_cases: Annotated[int, Field(strict=True, ge=0, le=180)]
    hard_regression_rounds: tuple[Round, ...] = Field(max_length=3)
    unresolved_cases: Annotated[int, Field(strict=True, ge=0, le=180)]
    actual_total_cost_delta_cny: MoneyDelta | None
    estimated_total_cost_delta_cny: MoneyDelta | None
    comparison_status: ComparisonStatus
    observed_at: AwareDatetime
    publication_qualification: Literal["not_issued"] = "not_issued"

    @model_validator(mode="after")
    def complete_pair(self) -> Self:
        a, b = self.baseline.receipt.document, self.candidate.receipt.document
        if (
            a.candidate.object_id == b.candidate.object_id
            or a.run_id == b.run_id
            or self.baseline.release_version == self.candidate.release_version
            or (a.scope.tenant_id, a.scope.organization_id)
            != (b.scope.tenant_id, b.scope.organization_id)
            or len({(v.round_number, v.case_id) for v in self.cases}) != 180
            or len({v.baseline_task_id for v in self.cases}) != 180
            or len({v.candidate_task_id for v in self.cases}) != 180
            or tuple(v.round_number for v in self.rounds) != (1, 2, 3)
        ):
            raise ValueError("Comparison requires two original versions and all 180 paired cases")
        return self
