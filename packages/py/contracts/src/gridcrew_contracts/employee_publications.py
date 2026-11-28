"""Server-owned publication commands, source references and atomic business receipts."""

from typing import Literal, Self
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract, non_nil_uuid
from gridcrew_contracts.evaluation_adjudications import JudgmentStatus
from gridcrew_contracts.evaluation_comparisons import ComparisonStatus, PublishedBaselineSource
from gridcrew_contracts.evaluation_results import EvaluationResultReceipt
from gridcrew_contracts.publication_funding import PublicationFundingView

PUBLICATION_NAMESPACE = uuid5(NAMESPACE_URL, "gridcrew/employee-publication/v1")
PUBLICATION_WORKFLOW = "GridCrewEmployeePublicationWorkflow"
PUBLICATION_WORKFLOW_QUEUE = "gridcrew.execution.workflow.v1"
PUBLICATION_QUEUE = "gridcrew.execution.publication.v1"
PUBLICATION_COMMIT = "gridcrew.employee_publication.verify_and_commit.v1"
PUBLICATION_DISPATCH_KIND = "publication"


def publication_command_id(operation_id: UUID) -> UUID:
    return uuid5(operation_id, "employee-publication-command:v1")


def publication_dispatch_id(operation_id: UUID) -> UUID:
    return uuid5(operation_id, "employee-publication-dispatch:v1")


def publication_workflow_id(tenant_id: UUID, operation_id: UUID) -> str:
    return f"gridcrew.employee-publication.{tenant_id}.{operation_id}"


class RequestEmployeePublication(FrozenContract):
    candidate_checksum: Checksum
    dependency_checksum: Checksum
    evaluation_run_id: UUID
    evaluation_result_id: UUID
    baseline_run_id: UUID | None = None
    baseline_result_id: UUID | None = None

    @model_validator(mode="after")
    def original_results(self) -> Self:
        for name in (
            "evaluation_run_id",
            "evaluation_result_id",
            "baseline_run_id",
            "baseline_result_id",
        ):
            value = getattr(self, name)
            if value is not None:
                non_nil_uuid(value, name)
        if (self.baseline_run_id is None) != (self.baseline_result_id is None):
            raise ValueError("A comparison requires both original baseline references")
        if self.baseline_run_id == self.evaluation_run_id:
            raise ValueError("Publication comparison requires a different original Run")
        return self


class PublicationWorkflowReference(FrozenContract):
    schema_version: Literal[1] = 1
    tenant_id: UUID
    operation_id: UUID
    release_id: UUID
    request_checksum: Checksum
    command_id: UUID

    @model_validator(mode="after")
    def original_command(self) -> Self:
        for name in ("tenant_id", "operation_id", "release_id", "command_id"):
            non_nil_uuid(getattr(self, name), name)
        if self.command_id != publication_command_id(self.operation_id):
            raise ValueError("Publication requires its original stable command")
        return self


class EmployeePublicationOperation(FrozenContract):
    reference: PublicationWorkflowReference
    employee_id: UUID
    organization_id: UUID
    request: RequestEmployeePublication
    requested_by: UUID
    requested_at: AwareDatetime

    @model_validator(mode="after")
    def real_owner(self) -> Self:
        for name in ("employee_id", "organization_id", "requested_by"):
            non_nil_uuid(getattr(self, name), name)
        return self


class PublicationComparisonProof(FrozenContract):
    baseline: EvaluationResultReceipt
    candidate: EvaluationResultReceipt
    baseline_freshness: Literal["same_as_current_sources", "changed_since_collection"]
    candidate_freshness: Literal["same_as_current_sources", "changed_since_collection"]
    comparison_status: ComparisonStatus
    comparison_checksum: Checksum
    dataset_equivalence_checksum: Checksum
    suite_equivalence_checksum: Checksum
    input_equivalence_checksum: Checksum
    baseline_publication: PublishedBaselineSource | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


PublicationReason = Literal[
    "evaluation_not_passed",
    "evaluation_sources_changed",
    "shared_funding_not_passed",
    "comparison_required",
    "comparison_not_clear",
]


class EmployeePublicationProof(FrozenContract):
    """Small original references; the source graph is re-read by the server before creation."""

    reference: PublicationWorkflowReference
    employee_id: UUID
    candidate_checksum: Checksum
    dependency_checksum: Checksum
    evaluation: EvaluationResultReceipt
    evaluation_freshness: Literal["same_as_current_sources", "changed_since_collection"]
    comparison: PublicationComparisonProof | None
    previous_publication_id: UUID | None
    funding: PublicationFundingView
    native_run_id: str = Field(min_length=1, max_length=64)
    observed_at: AwareDatetime
    evaluation_basis: Literal["observed_usage_reference_v2"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @property
    def reasons(self) -> tuple[PublicationReason, ...]:
        reasons: list[PublicationReason] = []
        if self.evaluation.document.status != "passed":
            reasons.append("evaluation_not_passed")
        if self.evaluation_freshness != "same_as_current_sources":
            reasons.append("evaluation_sources_changed")
        if self.funding.status != "passed":
            reasons.append("shared_funding_not_passed")
        if self.previous_publication_id is not None and self.comparison is None:
            reasons.append("comparison_required")
        if self.comparison is not None and (
            self.comparison.comparison_status != "no_observed_regression"
            or (
                self.comparison.baseline_freshness != "same_as_current_sources"
                and self.comparison.baseline_publication is None
            )
            or self.comparison.candidate_freshness != "same_as_current_sources"
        ):
            reasons.append("comparison_not_clear")
        return tuple(reasons)

    @property
    def decision(self) -> JudgmentStatus:
        if (
            self.evaluation.document.status == "failed"
            or self.funding.status == "failed"
            or (
                self.comparison is not None
                and self.comparison.comparison_status in {"hard_regression", "candidate_failed"}
            )
        ):
            return "failed"
        return "unknown" if self.reasons else "passed"

    @model_validator(mode="after")
    def bound_sources(self) -> Self:
        non_nil_uuid(self.employee_id, "employee_id")
        if self.previous_publication_id is not None:
            non_nil_uuid(self.previous_publication_id, "previous_publication_id")
        r, d, f = self.reference, self.evaluation.document, self.funding
        if (self.evaluation_basis is not None) != (f.verification_basis == "bounded_test_ledger"):
            raise ValueError("Publication evaluation and funding verification bases differ")
        if (
            (d.scope.tenant_id, d.candidate.object_id, d.candidate.checksum, d.dependency_checksum)
            != (r.tenant_id, r.release_id, self.candidate_checksum, self.dependency_checksum)
            or (f.tenant_id, f.employee_id, f.release_id, f.candidate_checksum)
            != (r.tenant_id, self.employee_id, r.release_id, self.candidate_checksum)
            or (self.comparison is not None and self.comparison.candidate != self.evaluation)
            or self.observed_at < max(d.created_at, f.observed_at)
        ):
            raise ValueError("Publication proof sources belong to another original candidate")
        if self.comparison is not None:
            b = self.comparison.baseline.document
            if b.scope.tenant_id != r.tenant_id or b.candidate.object_id == r.release_id:
                raise ValueError("Publication baseline must be another version in the same tenant")
            previous = self.comparison.baseline_publication
            if previous is not None and (
                previous.publication_id != self.previous_publication_id
                or self.comparison.baseline_freshness != "changed_since_collection"
                or b.status != "passed"
            ):
                raise ValueError("Historical baseline must be the exact prior passing publication")
        return self


class EmployeePublicationReceipt(FrozenContract):
    reference: PublicationWorkflowReference
    employee_id: UUID
    gate_id: UUID
    decision: JudgmentStatus
    reasons: tuple[PublicationReason, ...] = Field(max_length=5)
    proof_checksum: Checksum
    publication_id: UUID | None
    completed_at: AwareDatetime

    @model_validator(mode="after")
    def actual_outcome(self) -> Self:
        non_nil_uuid(self.employee_id, "employee_id")
        non_nil_uuid(self.gate_id, "gate_id")
        if self.publication_id is not None:
            non_nil_uuid(self.publication_id, "publication_id")
        if (
            (self.publication_id is not None) != (self.decision == "passed")
            or (not self.reasons) != (self.decision == "passed")
            or len(set(self.reasons)) != len(self.reasons)
        ):
            raise ValueError("Only an actual passed gate has a publication fact")
        return self


PublicationNativeStatus = Literal[
    "not_started",
    "running",
    "completed",
    "failed",
    "canceled",
    "terminated",
    "timed_out",
    "unavailable",
]


class PublicationNativeObservation(FrozenContract):
    reference: PublicationWorkflowReference
    status: PublicationNativeStatus
    receipt: EmployeePublicationReceipt | None = None

    @model_validator(mode="after")
    def actual_native_result(self) -> Self:
        if (self.receipt is not None) != (self.status == "completed") or (
            self.receipt is not None and self.receipt.reference != self.reference
        ):
            raise ValueError("Completed native publication requires its actual original receipt")
        return self


class EmployeePublicationOperationView(FrozenContract):
    operation: EmployeePublicationOperation
    dispatch_status: Literal[
        "pending", "leased", "acknowledged", "rejected", "outcome_unknown", "quarantined"
    ]
    native_status: PublicationNativeStatus
    receipt: EmployeePublicationReceipt | None

    @model_validator(mode="after")
    def original_receipt(self) -> Self:
        if self.native_status == "completed" and self.receipt is None:
            raise ValueError("Completed native publication requires its actual business receipt")
        if self.receipt is not None and (
            self.receipt.reference != self.operation.reference
            or self.receipt.employee_id != self.operation.employee_id
        ):
            raise ValueError("Publication receipt belongs to another original operation")
        return self
