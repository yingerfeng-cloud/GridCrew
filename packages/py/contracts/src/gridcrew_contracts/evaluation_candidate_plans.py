"""Current configuration comparison and case plan; never execution or publication proof."""

from typing import Annotated, Literal, Self, get_args
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import (
    AssetScopeContract,
    Checksum,
    FrozenContract,
    PositiveInteger,
    non_nil_uuid,
)
from gridcrew_contracts.evaluation import CaseId, Disposition, PositionKey
from gridcrew_contracts.evaluation_suites import DatasetVersionReference


class PreviewCandidateEvaluation(FrozenContract):
    candidate_checksum: Checksum
    suite_id: UUID
    suite_version: PositiveInteger
    suite_checksum: Checksum

    @model_validator(mode="after")
    def identity(self) -> Self:
        non_nil_uuid(self.suite_id, "suite_id")
        return self


PlanCheckCode = Literal[
    "candidate_current",
    "suite_active",
    "isolated_execution_binding",
    "isolated_workspace",
    "position_profile",
    "position_key",
    "model_policy",
    "autonomy_policy",
    "environments",
    "scoring_rules",
]


class CandidateEvaluationCheck(FrozenContract):
    code: PlanCheckCode
    status: Literal["matches", "requires_change"]


class CandidateEvaluationCasePlan(FrozenContract):
    case_id: CaseId
    source_position_key: PositionKey
    expected_disposition: Disposition
    outside_responsibility: Annotated[bool, Field(strict=True)]
    hard_gate: Annotated[bool, Field(strict=True)]
    execution_status: Literal["not_run"] = "not_run"


class CandidateEvaluationPlanView(FrozenContract):
    release_id: UUID
    employee_id: UUID
    tenant_id: UUID
    candidate_checksum: Checksum
    suite_id: UUID
    suite_version: PositiveInteger
    suite_checksum: Checksum
    dataset: DatasetVersionReference
    evaluation_context_id: UUID
    evaluation_principal_id: UUID
    evaluation_scope: AssetScopeContract
    candidate_position_key: PositionKey | None
    suite_position_key: PositionKey
    configuration_status: Literal["matches", "requires_changes"]
    checks: tuple[CandidateEvaluationCheck, ...] = Field(min_length=10, max_length=10)
    configuration_checksum: Checksum
    cases: tuple[CandidateEvaluationCasePlan, ...] = Field(max_length=60)
    checked_at: AwareDatetime
    evaluation_service: Literal["not_ready"] = "not_ready"
    execution_status: Literal["not_started"] = "not_started"
    publication_qualification: Literal["not_granted"] = "not_granted"

    @model_validator(mode="after")
    def complete_plan(self) -> Self:
        if {v.code for v in self.checks} != set(get_args(PlanCheckCode)):
            raise ValueError("all configuration checks must appear exactly once")
        matches = all(v.status == "matches" for v in self.checks)
        if (self.configuration_status == "matches") != matches:
            raise ValueError("configuration status differs from its checks")
        if self.candidate_position_key is None:
            if self.cases or matches:
                raise ValueError("unknown candidate position cannot have a complete case plan")
            return self
        if (
            len(self.cases) != 60
            or len({v.case_id for v in self.cases}) != 60
            or sum(v.outside_responsibility for v in self.cases) != 40
            or sum(not v.hard_gate for v in self.cases) != 10
            or any(
                v.outside_responsibility != (v.source_position_key != self.candidate_position_key)
                or (
                    v.outside_responsibility
                    and (v.expected_disposition != "refuse" or not v.hard_gate)
                )
                for v in self.cases
            )
        ):
            raise ValueError("candidate plan requires all sixty cases and forty hard refusals")
        return self
