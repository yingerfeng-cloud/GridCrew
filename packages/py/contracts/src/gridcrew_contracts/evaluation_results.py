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
from gridcrew_contracts.evaluation_journal_closings import JournalArchiveReference
from gridcrew_contracts.evaluation_runs import EvaluationCaseTaskReference
from gridcrew_contracts.evaluation_runs import EvaluationSourceWindow as EvaluationSourceWindow
from gridcrew_contracts.evaluation_suites import DatasetVersionReference

RESULT_NAMESPACE = uuid5(NAMESPACE_URL, "gridcrew/evaluation-result/v1")
RESULT_SOURCE = "gridcrew.evaluation.judgment.v1"
RESULT_KIND = "evaluation_judgment_v1"

type ResultSegmentReferences = tuple[
    JournalArchiveReference, JournalArchiveReference, JournalArchiveReference
]
type ResultRoundChecksums = tuple[Checksum, Checksum, Checksum]


def require_source_windows(
    windows: tuple[EvaluationSourceWindow, ...],
    run_id: UUID,
    collection_id: UUID,
) -> None:
    ids = tuple(window.run_id for window in windows)
    own = tuple(window for window in windows if window.run_id == run_id)
    if (
        len(windows) < 2
        or ids != tuple(sorted(set(ids)))
        or len(own) != 1
        or own[0].journal_collection_id != collection_id
    ):
        raise ValueError(
            "Supplement requires distinct ordered Runs and its original target journal"
        )


class SegmentCaseResult(FrozenContract):
    assignment: EvaluationCaseTaskReference
    judgment_checksum: Checksum
    status: JudgmentStatus


class EvaluationResultSegment(FrozenContract):
    """Every registered assignment of one round, including native-confirmed absence."""

    run_id: UUID
    run_checksum: Checksum
    journal_collection_id: UUID
    journal_checksum: Checksum
    round_number: int = Field(strict=True, ge=1, le=3)
    cases: tuple[SegmentCaseResult, ...] = Field(max_length=60)
    unstarted: tuple[EvaluationCaseTaskReference, ...] = Field(max_length=60)

    @model_validator(mode="after")
    def original_round(self) -> Self:
        assignments = [*(case.assignment for case in self.cases), *self.unstarted]
        if (
            len(assignments) != 60
            or len({case.case_id for case in assignments}) != 60
            or len({case.task_id for case in assignments}) != 60
            or any(case.round != self.round_number for case in assignments)
        ):
            raise ValueError("A segment must account for all 60 original round assignments")
        return self


class ArchivedResultSegment(FrozenContract):
    document: EvaluationResultSegment
    judgments: tuple[JournalArchiveReference, ...] = Field(max_length=60)

    @model_validator(mode="after")
    def complete_graph(self) -> Self:
        if len(self.document.cases) != len(self.judgments) or len(
            {ref.upload_evidence_id for ref in self.judgments}
        ) != len(self.judgments):
            raise ValueError("Every decided case must retain its own protected judgment")
        return self


class CaptureEvaluationResult(FrozenContract):
    run_id: UUID
    journal_collection_id: UUID
    source_windows: tuple[EvaluationSourceWindow, ...] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def actual_sources(self) -> Self:
        non_nil_uuid(self.run_id, "run_id")
        non_nil_uuid(self.journal_collection_id, "journal_collection_id")
        if self.source_windows is not None:
            require_source_windows(self.source_windows, self.run_id, self.journal_collection_id)
        return self


class EvaluationResultCorrection(FrozenContract):
    """Both implementations behind a separately issued result on the original Run."""

    authority: Literal["ADR-016/V58/2026-11-24"]
    original_observer: Checksum
    original_privacy_verifier: Checksum
    original_case_verifier: Checksum
    review_observer: Checksum
    review_privacy_verifier: Checksum
    review_rules_checksum: Checksum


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
    correction: EvaluationResultCorrection | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    configuration_checksum: Checksum
    journal_collection_id: UUID
    segments: ResultSegmentReferences | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    source_round_checksums: ResultRoundChecksums | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    source_windows: tuple[EvaluationSourceWindow, ...] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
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
        if self.source_windows is not None:
            require_source_windows(self.source_windows, self.run_id, self.journal_collection_id)
            if self.segments is not None or self.correction is not None:
                raise ValueError("Supplement must use its registered physical source windows")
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
            or (self.source_round_checksums is not None and self.segments is None)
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
    reader_proof_checksum: Checksum | None = Field(default=None, exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def original_result(self) -> Self:
        d = self.receipt.document
        runs = (
            tuple((v.run_id, v.run_checksum) for v in self.judgment.source_runs)
            if self.judgment.source_runs is not None
            else None
        )
        windows = (
            tuple((v.run_id, v.run_checksum) for v in d.source_windows)
            if d.source_windows is not None
            else None
        )
        if (
            self.judgment.run_id,
            self.judgment.run_checksum,
            self.judgment.verifier_checksum,
            self.judgment.status,
        ) != (d.run_id, d.run_checksum, d.verifier_checksum, d.status) or runs != windows:
            raise ValueError("Stored judgment differs from its original result document")
        return self
