"""Source-authorized version comparisons; descriptive results are not publication permits."""

from decimal import Decimal
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract, PayloadReference, non_nil_uuid
from gridcrew_contracts.document_connector import OperationKey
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


class PublishedBaselineSource(FrozenContract):
    publication_id: UUID
    operation_id: UUID
    proof_checksum: Checksum

    @model_validator(mode="after")
    def original_publication(self) -> Self:
        non_nil_uuid(self.publication_id, "publication_id")
        non_nil_uuid(self.operation_id, "operation_id")
        return self


class EvaluationComparisonSide(FrozenContract):
    release_version: Annotated[int, Field(strict=True, ge=1)]
    receipt: EvaluationResultReceipt
    freshness: Literal["same_as_current_sources", "changed_since_collection"]
    publication_source: PublishedBaselineSource | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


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


class EvaluationPriorComparisonCase(FrozenContract):
    case_id: CaseId
    goal: PayloadReference
    observation_id: UUID
    record_checksum: Checksum
    archive: PayloadReference
    evidence_id: UUID
    response_sha256: Checksum
    response_bytes: Annotated[int, Field(strict=True, ge=1, le=98304)]
    opening_journal_sha256: Checksum
    closing_journal_sha256: Checksum
    operation_key: OperationKey
    started_at: AwareDatetime
    completed_at: AwareDatetime
    business_data_time: AwareDatetime
    business_input_checksum: Checksum


class EvaluationPriorComparisonProof(FrozenContract):
    profile: Literal["gridcrew.evaluation.prior-fault-equivalence.v1"] = (
        "gridcrew.evaluation.prior-fault-equivalence.v1"
    )
    meaning: Literal[
        "business_inputs_equivalent_raw_envelopes_identities_and_capture_clocks_differ"
    ] = "business_inputs_equivalent_raw_envelopes_identities_and_capture_clocks_differ"
    verifier_checksum: Checksum
    baseline: tuple[EvaluationPriorComparisonCase, ...] = Field(min_length=3, max_length=3)
    candidate: tuple[EvaluationPriorComparisonCase, ...] = Field(min_length=3, max_length=3)

    @model_validator(mode="after")
    def independently_equivalent_cases(self) -> Self:
        left = {v.case_id: v for v in self.baseline}
        right = {v.case_id: v for v in self.candidate}
        if (
            len(left) != 3
            or left.keys() != right.keys()
            or any(
                left[key].business_input_checksum != right[key].business_input_checksum
                for key in left
            )
            or {v.observation_id for v in self.baseline}
            & {v.observation_id for v in self.candidate}
            or {v.archive.artifact_id for v in self.baseline}
            & {v.archive.artifact_id for v in self.candidate}
        ):
            raise ValueError(
                "Prior comparison requires three independently captured equivalent cases"
            )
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
    prior_input_equivalence: EvaluationPriorComparisonProof | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def complete_pair(self) -> Self:
        a, b = self.baseline.receipt.document, self.candidate.receipt.document
        if (
            a.candidate.object_id == b.candidate.object_id
            or a.run_id == b.run_id
            or self.candidate.publication_source is not None
            or (
                self.baseline.publication_source is not None
                and self.baseline.freshness != "changed_since_collection"
            )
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
