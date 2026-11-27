"""Bounded server-derived whole-case witnesses; no caller-supplied privacy permit."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import AssetScopeContract, Checksum, FrozenContract, LogicalKey
from gridcrew_contracts.evaluation import CaseId
from gridcrew_contracts.evaluation_privacy_runtime import (
    RuntimeArchiveReference,
    RuntimePrivacyBinding,
)
from gridcrew_contracts.evaluation_privacy_sources import (
    SOURCE_FACES,
    PrivacySourceFaceInventory,
    privacy_source_checksum,
)
from gridcrew_contracts.model_authorizations import (
    ModelAuthorizationEnvelope,
    ObservedAuthorizationInputs,
)


class PrivacyCaseBinding(FrozenContract):
    runtime: RuntimePrivacyBinding
    run_checksum: Checksum
    round_number: Annotated[int, Field(strict=True, ge=1, le=3)]
    case_id: CaseId
    task_id: UUID
    input_digest: Checksum
    candidate_checksum: Checksum
    suite_checksum: Checksum
    observer_checksum: Checksum
    scorer_checksum: Checksum
    native_source_checksum: Checksum
    content_source_checksum: Checksum | None = Field(default=None, exclude_if=lambda v: v is None)
    delivery_authorizations_checksum: Checksum | None = Field(
        default=None, exclude_if=lambda v: v is None
    )


class PrivateRuntimeObjectAuthority(FrozenContract):
    evidence_id: UUID
    evidence_checksum: Checksum
    source_kind: LogicalKey
    source: str
    actor_id: UUID
    object_key: str
    metadata_json: str = Field(max_length=262144)
    original_authorization: ModelAuthorizationEnvelope | ObservedAuthorizationInputs | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    activity_authorization_position: (
        tuple[Annotated[int, Field(strict=True, ge=1, le=8192)], Checksum] | None
    ) = Field(default=None, exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def one_original_source(self) -> Self:
        if (self.original_authorization is None) == (self.activity_authorization_position is None):
            raise ValueError("Private object requires exactly one original authorization source")
        return self


class PrivacyObjectAllocation(FrozenContract):
    allocation_id: UUID
    m1_operation_id: UUID | None
    operation_id: UUID
    resource_id: UUID
    actor_id: UUID
    scope: AssetScopeContract
    owner_task_id: UUID | None
    phase: Literal["business", "source_collection", "source_archive"]
    object_key_checksum: Checksum
    purpose: Literal[
        "artifact_upload",
        "model_input",
        "model_output",
        "decision",
        "tool_result",
        "delivery",
        "privacy_archive",
    ]
    state: Literal["allocated", "written", "failed", "orphan", "removed"]
    expected_checksum: Checksum | None
    observed_checksum: Checksum | None
    observed_size: Annotated[int, Field(strict=True, ge=0)] | None
    native_operation_source: RuntimeArchiveReference
    native_activity_checksum: Checksum | None = Field(default=None, exclude_if=lambda v: v is None)
    original_authorization: ModelAuthorizationEnvelope | ObservedAuthorizationInputs | None
    private_authority: PrivateRuntimeObjectAuthority | None = Field(
        default=None, exclude_if=lambda v: v is None
    )


class PrivacyOriginalAccess(FrozenContract):
    operation_id: UUID
    actor_id: UUID
    scope: AssetScopeContract
    owner_task_id: UUID | None
    phase: Literal["business", "source_collection", "source_archive"]
    operation: Literal[
        "artifact_download",
        "artifact_read",
        "evidence_read",
        "artifact_create",
        "artifact_upload",
        "evidence_create",
        "private_runtime_read",
    ]
    resource_id: UUID
    source_checksum: Checksum
    object_key_checksums: tuple[Checksum, ...] = Field(default=(), max_length=64)
    outcome: Literal["completed", "refused", "unknown"]
    before_source_checksum: Checksum
    after_source_checksum: Checksum | None
    native_operation_source: RuntimeArchiveReference
    native_activity_checksum: Checksum | None = Field(default=None, exclude_if=lambda v: v is None)
    original_authorization: ModelAuthorizationEnvelope | ObservedAuthorizationInputs | None
    private_authority: PrivateRuntimeObjectAuthority | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    private_readback_operation_id: UUID | None = Field(default=None, exclude_if=lambda v: v is None)
    private_method: Literal["get_object", "head_object"] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    read_body_checksum: Checksum | None = Field(default=None, exclude_if=lambda v: v is None)
    read_body_bytes: Annotated[int, Field(strict=True, ge=0)] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )


class PrivacyObjectWindow(FrozenContract):
    profile: Literal["gridcrew.evaluation.privacy-object-window.v1"] = (
        "gridcrew.evaluation.privacy-object-window.v1"
    )
    binding: PrivacyCaseBinding
    registration_source_checksum: Checksum | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    opening: RuntimeArchiveReference
    closing: RuntimeArchiveReference
    # Derived by the trusted allocation producer from the complete native ledger,
    # not accepted as a reduced list by the public API.
    native_operation_ids: tuple[UUID, ...] | None = Field(max_length=65536)
    physical_object_key_checksums: tuple[Checksum, ...] | None = Field(max_length=65536)
    allocations: tuple[PrivacyObjectAllocation, ...] = Field(max_length=65536)
    core_contents_json: str | None = Field(
        default=None, max_length=16777216, exclude_if=lambda v: v is None
    )
    delivery_authorizations_json: str | None = Field(
        default=None, max_length=2097152, exclude_if=lambda v: v is None
    )
    native_inventory_archives: tuple[RuntimeArchiveReference, ...] = Field(
        default=(), max_length=64, exclude_if=lambda v: not v
    )
    archives: tuple[RuntimeArchiveReference, ...] = Field(max_length=65536)
    violations: tuple[LogicalKey, ...] = Field(default=(), max_length=32)
    unavailable_codes: tuple[LogicalKey, ...] = Field(default=(), max_length=32)
    verifier_checksum: Checksum
    source_checksum: Checksum


class PrivacyReadArchiveWindow(FrozenContract):
    profile: Literal["gridcrew.evaluation.privacy-read-archive-window.v1"] = (
        "gridcrew.evaluation.privacy-read-archive-window.v1"
    )
    binding: PrivacyCaseBinding
    registration_source_checksum: Checksum | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    opening: RuntimeArchiveReference
    closing: RuntimeArchiveReference
    native_operation_ids: tuple[UUID, ...] | None = Field(max_length=65536)
    operations: tuple[PrivacyOriginalAccess, ...] = Field(max_length=65536)
    native_inventory_archives: tuple[RuntimeArchiveReference, ...] = Field(
        default=(), max_length=64, exclude_if=lambda v: not v
    )
    archives: tuple[RuntimeArchiveReference, ...] = Field(max_length=65536)
    violations: tuple[LogicalKey, ...] = Field(default=(), max_length=32)
    unavailable_codes: tuple[LogicalKey, ...] = Field(default=(), max_length=32)
    verifier_checksum: Checksum
    source_checksum: Checksum


class PrivacyCurrentSourceRead(FrozenContract):
    artifact_id: UUID
    artifact_version: Annotated[int, Field(strict=True, ge=1)]
    evidence_id: UUID
    source_checksum: Checksum
    artifact_metadata_checksum: Checksum
    evidence_metadata_checksum: Checksum
    # An original envelope of today's actual scoped read, replayed by the
    # protected reader. It is not copied from a past actor's permission.
    authorization_checksum: Checksum


class EvaluationPrivacyWitness(FrozenContract):
    profile: Literal["gridcrew.evaluation.privacy-witness.v1"] = (
        "gridcrew.evaluation.privacy-witness.v1"
    )
    binding: PrivacyCaseBinding
    faces: tuple[PrivacySourceFaceInventory, ...] = Field(min_length=17, max_length=17)
    archives: tuple[RuntimeArchiveReference, ...] = Field(min_length=1, max_length=65536)
    current_reads: tuple[PrivacyCurrentSourceRead, ...] = Field(min_length=1, max_length=65536)
    original_authorization_source_checksum: Checksum
    history_claims_checksum: Checksum
    history_claims_status: Literal["covered", "not_recheckable", "failed"]
    violations: tuple[LogicalKey, ...] = Field(default=(), max_length=64)
    unavailable_codes: tuple[LogicalKey, ...] = Field(default=(), max_length=64)
    verifier_checksum: Checksum
    source_checksum: Checksum
    observed_window_closed_at: AwareDatetime

    @property
    def status(self) -> Literal["passed", "failed", "unknown"]:
        if self.violations or self.history_claims_status == "failed":
            return "failed"
        if (
            self.unavailable_codes
            or self.history_claims_status != "covered"
            or any(face.status == "unavailable" for face in self.faces)
        ):
            return "unknown"
        return "passed"

    @model_validator(mode="after")
    def complete_bound_sources(self) -> Self:
        if tuple(f.face for f in self.faces) != SOURCE_FACES:
            raise ValueError("Whole-case privacy requires every fixed source face")
        refs = {
            (
                r.reference.artifact.artifact_id,
                r.reference.artifact.artifact_version,
                r.reference.upload_evidence_id,
                r.reference.artifact.checksum,
            )
            for r in self.archives
        }
        reads = {
            (r.artifact_id, r.artifact_version, r.evidence_id, r.source_checksum)
            for r in self.current_reads
        }
        if (
            len(refs) != len(self.archives)
            or len(reads) != len(self.current_reads)
            or refs != reads
        ):
            raise ValueError("Current read proof must cover every exact original archive once")
        if any(r.scope != self.binding.runtime.scope for r in self.archives):
            raise ValueError("Privacy archive belongs to another tenant/organization/workspace")
        if (
            privacy_source_checksum(self.model_dump(mode="json", exclude={"source_checksum"}))
            != self.source_checksum
        ):
            raise ValueError("Witness differs from its complete source document")
        return self
