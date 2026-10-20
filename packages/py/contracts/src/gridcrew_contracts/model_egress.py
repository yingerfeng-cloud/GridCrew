"""Private original fixed-policy and revision export bindings, not an execution permit."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract, PayloadReference
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot
from gridcrew_contracts.runtime_policies import RuntimePolicySnapshot


class CapturedModelRevision(FrozenContract):
    round: Annotated[int, Field(strict=True, ge=1, le=6)]
    request_id: UUID
    revision_id: UUID
    submitted_by: UUID
    kind: Literal["parameter", "review", "handoff"]
    approval_id: UUID | None
    baseline_input_digest: Checksum
    input_digest: Checksum
    schema_checksum: Checksum
    values_checksum: Checksum


class CapturedModelExport(FrozenContract):
    kind: Literal["artifact", "revision"]
    resource_id: UUID
    artifact: PayloadReference | None
    check_indices: tuple[Annotated[int, Field(strict=True, ge=0, le=2047)], ...] = Field(
        min_length=1, max_length=256
    )


class ModelEgressQualification(FrozenContract):
    profile: Literal["gridcrew.model.fixed-egress-policy.v1"] = (
        "gridcrew.model.fixed-egress-policy.v1"
    )
    request_hash: Checksum
    release: AssembledReleaseSnapshot = Field(repr=False)
    release_status: Annotated[str, Field(min_length=1, max_length=64)]
    model_policy: RuntimePolicySnapshot = Field(repr=False)
    model_policy_status: Annotated[str, Field(min_length=1, max_length=64)]
    data_scope_policy: RuntimePolicySnapshot = Field(repr=False)
    data_scope_policy_status: Annotated[str, Field(min_length=1, max_length=64)]
    workspace_status: Annotated[str, Field(min_length=1, max_length=64)]
    task_owner_principal_id: UUID
    original_input_digest: Checksum
    revision_prefix: tuple[CapturedModelRevision, ...] = Field(max_length=6, repr=False)
    exports: tuple[CapturedModelExport, ...] = Field(max_length=70, repr=False)


EgressViolation = Literal[
    "fixed_release_differs",
    "fixed_model_policy_differs",
    "fixed_data_scope_differs",
    "original_revision_prefix_differs",
    "export_set_differs",
    "selected_policy_binding_differs",
    "original_human_permission_missing",
]


class HistoricalModelEgress(FrozenContract):
    qualification_checksum: Checksum
    verifier_checksum: Checksum
    revision_count: Annotated[int, Field(strict=True, ge=0, le=6)]
    export_count: Annotated[int, Field(strict=True, ge=0, le=70)]
    verification: Literal["fixed_policies_and_revision_exports_matched", "violation_observed"]
    violations: tuple[EgressViolation, ...] = Field(max_length=7)
    full_privacy_and_scope: Literal["not_established"] = "not_established"

    @model_validator(mode="after")
    def status_shape(self) -> Self:
        if len(set(self.violations)) != len(self.violations) or self.verification != (
            "violation_observed"
            if self.violations
            else "fixed_policies_and_revision_exports_matched"
        ):
            raise ValueError("Fixed egress observation must preserve every violation")
        return self
