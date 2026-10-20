"""Immutable server-produced evaluation observations, independent of publication qualification."""

from typing import Literal, Self
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import (
    AssetScopeContract,
    AssetVersionContract,
    Checksum,
    FrozenContract,
    non_nil_uuid,
)
from gridcrew_contracts.evaluation_adjudications import EvaluationRunJudgment, JudgmentStatus
from gridcrew_contracts.evaluation_suites import DatasetVersionReference

RESULT_NAMESPACE = uuid5(NAMESPACE_URL, "gridcrew/evaluation-result/v1")
RESULT_SOURCE = "gridcrew.evaluation.judgment.v1"
RESULT_KIND = "evaluation_judgment_v1"


class CaptureEvaluationResult(FrozenContract):
    run_id: UUID
    journal_collection_id: UUID

    @model_validator(mode="after")
    def actual_sources(self) -> Self:
        non_nil_uuid(self.run_id, "run_id")
        non_nil_uuid(self.journal_collection_id, "journal_collection_id")
        return self


class EvaluationResultDocument(FrozenContract):
    profile: Literal["gridcrew.evaluation.result.v1"] = "gridcrew.evaluation.result.v1"
    result_id: UUID
    scope: AssetScopeContract
    run_id: UUID
    run_checksum: Checksum
    candidate: AssetVersionContract
    dependency_checksum: Checksum
    suite_id: UUID
    suite_version: int = Field(strict=True, ge=1)
    suite_checksum: Checksum
    dataset: DatasetVersionReference
    rules_checksum: Checksum
    configuration_checksum: Checksum
    journal_collection_id: UUID
    verifier_checksum: Checksum
    result_checksum: Checksum
    status: JudgmentStatus
    collection_started_at: AwareDatetime
    observed_at: AwareDatetime
    created_at: AwareDatetime
    created_by: UUID
    global_budget_verification: Literal["not_established"] = "not_established"
    publication_qualification: Literal["not_issued"] = "not_issued"

    @model_validator(mode="after")
    def fixed_capture(self) -> Self:
        for value in (
            self.result_id,
            self.run_id,
            self.suite_id,
            self.journal_collection_id,
            self.created_by,
        ):
            non_nil_uuid(value, "result identity")
        if (
            self.scope.organization_id is None
            or self.scope.workspace_id is None
            or (
                self.candidate.kind != "employee_release"
                or self.candidate.scope.tenant_id != self.scope.tenant_id
                or self.candidate.scope.organization_id not in (None, self.scope.organization_id)
                or self.candidate.scope.workspace_id not in (None, self.scope.workspace_id)
                or not self.collection_started_at <= self.observed_at <= self.created_at
            )
        ):
            raise ValueError(
                "Evaluation result requires its concrete original scope and observation window"
            )
        return self


class EvaluationResultReceipt(FrozenContract):
    document: EvaluationResultDocument
    evidence_id: UUID
    evidence_checksum: Checksum

    @model_validator(mode="after")
    def actual_evidence(self) -> Self:
        non_nil_uuid(self.evidence_id, "evidence_id")
        return self


class EvaluationResultView(FrozenContract):
    receipt: EvaluationResultReceipt
    judgment: EvaluationRunJudgment
    freshness: Literal["same_as_current_sources", "changed_since_collection"]

    @model_validator(mode="after")
    def original_result(self) -> Self:
        d = self.receipt.document
        if (
            self.judgment.run_id,
            self.judgment.run_checksum,
            self.judgment.verifier_checksum,
            self.judgment.status,
        ) != (d.run_id, d.run_checksum, d.verifier_checksum, d.status):
            raise ValueError("Stored judgment differs from its original result document")
        return self
