"""Evaluation discovery and native collection observations; no derived release qualification."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract, non_nil_uuid
from gridcrew_contracts.evaluation_run_views import EvaluationRunView
from gridcrew_contracts.evaluation_workflow import (
    EvaluationWorkflowReference,
    EvaluationWorkflowResult,
)

NativeEvaluationStatus = Literal[
    "running", "completed", "failed", "cancelled", "terminated", "timed_out", "continued_as_new"
]
EvaluationTransportStatus = Literal[
    "pending", "leased", "acknowledged", "rejected", "outcome_unknown", "quarantined"
]


class EvaluationRunPage(FrozenContract):
    items: tuple[EvaluationRunView, ...] = Field(max_length=20)
    next_offset: Annotated[int, Field(strict=True, ge=1)] | None


class EvaluationResultLocator(FrozenContract):
    result_id: UUID
    run_id: UUID
    run_checksum: Checksum
    created_at: AwareDatetime
    created_by: UUID
    assessment: Literal["requires_current_source_read"] = "requires_current_source_read"

    @model_validator(mode="after")
    def actual_identity(self) -> Self:
        for name in ("result_id", "run_id", "created_by"):
            non_nil_uuid(getattr(self, name), name)
        return self


class EvaluationResultPage(FrozenContract):
    items: tuple[EvaluationResultLocator, ...] = Field(max_length=20)
    next_offset: Annotated[int, Field(strict=True, ge=1)] | None


class EvaluationCollectionNative(FrozenContract):
    reference: EvaluationWorkflowReference
    namespace: Annotated[str, Field(min_length=1, max_length=256)]
    workflow_id: Annotated[str, Field(min_length=1, max_length=256)]
    first_run_id: Annotated[str, Field(min_length=1, max_length=64)]
    current_run_id: Annotated[str, Field(min_length=1, max_length=64)]
    status: NativeEvaluationStatus
    started_at: AwareDatetime
    closed_at: AwareDatetime | None
    observed_at: AwareDatetime
    result: EvaluationWorkflowResult | None = None

    @model_validator(mode="after")
    def closed_result(self) -> Self:
        if (
            (self.status == "running") != (self.closed_at is None)
            or (self.status == "completed") != (self.result is not None)
            or (self.result is not None and self.result.reference != self.reference)
        ):
            raise ValueError("Native evaluation close and result references disagree")
        return self


class EvaluationCollectionView(FrozenContract):
    run_id: UUID
    run_checksum: Checksum
    registered: bool
    transport_status: EvaluationTransportStatus | None
    native: EvaluationCollectionNative | None
    native_availability: Literal["not_registered", "not_started", "available", "unavailable"]
    observed_at: AwareDatetime
    publication_qualification: Literal["not_issued"] = "not_issued"

    @model_validator(mode="after")
    def explicit_observation(self) -> Self:
        if (
            self.registered != (self.transport_status is not None)
            or (not self.registered) != (self.native_availability == "not_registered")
            or (self.native is not None) != (self.native_availability == "available")
            or (
                self.native is not None
                and (
                    self.native.reference.run_id != self.run_id
                    or self.native.reference.run_checksum != self.run_checksum
                )
            )
        ):
            raise ValueError("Collection transport cannot imply a native result")
        return self
