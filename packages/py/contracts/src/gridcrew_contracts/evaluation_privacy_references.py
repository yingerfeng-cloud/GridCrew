"""Compact references to completely verified originals, never a caller privacy permit."""

from typing import Annotated, Literal, Self

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract, LogicalKey
from gridcrew_contracts.evaluation_privacy_sources import (
    PRIVACY_SOURCE_MAX_MEMBERS,
    SOURCE_FACES,
    PrivacySourceFace,
)
from gridcrew_contracts.evaluation_privacy_witness import PrivacyCaseBinding

# A compact reference must represent every member admitted by its full inventory.
MemberCount = Annotated[int, Field(strict=True, ge=0, le=PRIVACY_SOURCE_MAX_MEMBERS)]


class PrivacyFaceReference(FrozenContract):
    face: PrivacySourceFace
    # Hash covers every member, mismatch and original zero-set basis, not this summary.
    inventory_checksum: Checksum
    expected_count: MemberCount | None
    observed_count: MemberCount
    missing_count: MemberCount
    unexpected_count: MemberCount
    differing_count: MemberCount
    unavailable_codes: tuple[LogicalKey, ...] = Field(max_length=32)
    zero_basis_checksums: tuple[Checksum, ...] = Field(max_length=8)
    status: Literal["inventory_observed", "zero_members_proven", "unavailable"]

    @model_validator(mode="after")
    def complete_counts(self) -> Self:
        differences = (self.missing_count, self.unexpected_count, self.differing_count)
        if self.expected_count is None:
            if any(differences) or self.zero_basis_checksums:
                raise ValueError("Unknown expected members cannot claim set differences or zero")
        elif (
            self.missing_count > self.expected_count
            or self.unexpected_count > self.observed_count
            or self.expected_count - self.observed_count
            != self.missing_count - self.unexpected_count
            or self.differing_count > self.expected_count - self.missing_count
            or self.differing_count > self.observed_count - self.unexpected_count
        ):
            raise ValueError("Privacy reference counts differ from complete set cardinalities")
        if self.zero_basis_checksums and self.expected_count != 0:
            raise ValueError("Zero-set basis requires an actually empty expected set")
        status = (
            "unavailable"
            if self.expected_count is None or self.unavailable_codes or any(differences)
            else "inventory_observed"
            if self.expected_count
            else "zero_members_proven"
            if self.zero_basis_checksums
            else "unavailable"
        )
        if self.status != status:
            raise ValueError("Privacy reference cannot improve its original inventory status")
        return self


class EvaluationCasePrivacyReference(FrozenContract):
    profile: Literal["gridcrew.evaluation.case-privacy-reference.v1"] = (
        "gridcrew.evaluation.case-privacy-reference.v1"
    )
    # The same protected Run binding resolves the original shared M1 archive/index.
    # Independent readers still reauthorize and recheck that complete source set.
    binding: PrivacyCaseBinding
    inventory_checksum: Checksum
    witness_checksum: Checksum
    archives_checksum: Checksum
    archive_count: Annotated[int, Field(strict=True, ge=1, le=65536)]
    current_reads_checksum: Checksum
    current_read_count: Annotated[int, Field(strict=True, ge=1, le=65536)]
    faces: tuple[PrivacyFaceReference, ...] = Field(min_length=17, max_length=17)
    original_authorization_source_checksum: Checksum
    history_claims_checksum: Checksum
    history_claims_status: Literal["covered", "not_recheckable", "failed"]
    violations: tuple[LogicalKey, ...] = Field(max_length=64)
    unavailable_codes: tuple[LogicalKey, ...] = Field(max_length=64)
    verifier_checksum: Checksum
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
    def complete_reference(self) -> Self:
        if tuple(face.face for face in self.faces) != SOURCE_FACES:
            raise ValueError("Privacy reference requires all original source faces in order")
        if self.archive_count != self.current_read_count:
            raise ValueError("Privacy reference must retain complete archive/read coverage")
        return self
