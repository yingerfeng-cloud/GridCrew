"""Server-derived required source sets; no completeness, privacy or execution permit."""

from __future__ import annotations

import hashlib
import json
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import (
    AssetScopeContract,
    Checksum,
    FrozenContract,
    LogicalKey,
    PayloadReference,
)
from gridcrew_contracts.evaluation import CaseId

SOURCE_FACES: tuple[PrivacySourceFace, ...] = (
    "native_histories",
    "raw_history_members",
    "model_calls",
    "model_attempts",
    "model_sends",
    "model_receipts",
    "capability_registrations",
    "capability_dispatches",
    "capability_results",
    "delivery",
    "journal",
    "original_objects",
    "historical_authorization",
    "process_roster",
    "process_outputs",
    "telemetry",
    "read_exports",
)
type PrivacySourceFace = Literal[
    "native_histories",
    "raw_history_members",
    "model_calls",
    "model_attempts",
    "model_sends",
    "model_receipts",
    "capability_registrations",
    "capability_dispatches",
    "capability_results",
    "delivery",
    "journal",
    "original_objects",
    "historical_authorization",
    "process_roster",
    "process_outputs",
    "telemetry",
    "read_exports",
]


def privacy_source_checksum(value: object) -> str:
    raw = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    if len(raw) > 134217728:
        raise ValueError("Privacy source inventory exceeds its complete byte bound")
    return hashlib.sha256(raw).hexdigest()


class PrivacyPlanAssignment(FrozenContract):
    round_number: Annotated[int, Field(strict=True, ge=1, le=3)]
    case_id: CaseId
    task_id: UUID
    input_digest: Checksum


class EvaluationPrivacyPlan(FrozenContract):
    profile: Literal[
        "gridcrew.evaluation.privacy-source-plan.v1", "gridcrew.evaluation.privacy-source-plan.v2"
    ] = "gridcrew.evaluation.privacy-source-plan.v1"
    run_id: UUID
    scope: AssetScopeContract
    # Excludes generated opening references, avoiding self-referential hashes.
    snapshot_checksum: Checksum
    candidate_checksum: Checksum
    suite_checksum: Checksum
    dataset_checksum: Checksum
    rules_checksum: Checksum
    observer_checksum: Checksum | None
    assignments: tuple[PrivacyPlanAssignment, ...] = Field(min_length=180, max_length=180)
    required_faces: tuple[PrivacySourceFace, ...] = Field(min_length=17, max_length=17)
    compiler_checksum: Checksum
    checksum: Checksum
    witness_verifier_checksum: Checksum | None = Field(default=None, exclude_if=lambda v: v is None)
    window_id: UUID | None = Field(default=None, exclude_if=lambda v: v is None)
    assessment: Literal["required_sources_only"] = "required_sources_only"

    @model_validator(mode="after")
    def exact_inventory(self) -> Self:
        if (
            self.required_faces != SOURCE_FACES
            or self.scope.organization_id is None
            or self.scope.workspace_id is None
        ):
            raise ValueError("Privacy source plan requires every fixed face and exact scope")
        if (self.profile.endswith(".v2")) != (
            self.witness_verifier_checksum is not None and self.window_id is not None
        ):
            raise ValueError("Whole privacy plan requires its frozen verifier and native window")
        if self.profile.endswith(".v1") and (
            self.witness_verifier_checksum is not None or self.window_id is not None
        ):
            raise ValueError("Historical source plans cannot acquire later witness pins")
        keys = [(a.round_number, a.case_id) for a in self.assignments]
        if keys != sorted(set(keys)) or len({a.task_id for a in self.assignments}) != 180:
            raise ValueError("Privacy source plan requires sorted unique actual assignments")
        groups = [{a.case_id for a in self.assignments if a.round_number == n} for n in (1, 2, 3)]
        if len(groups[0]) != 60 or not groups[0] == groups[1] == groups[2]:
            raise ValueError("Privacy source plan requires the same sixty cases in three rounds")
        if (
            privacy_source_checksum(self.model_dump(mode="json", exclude={"checksum"}))
            != self.checksum
        ):
            raise ValueError("Privacy source plan differs from its complete document checksum")
        return self


class PrivacySourceReference(FrozenContract):
    kind: Literal["process_roster", "route_inventory"]
    scope: AssetScopeContract
    artifact: PayloadReference
    evidence_id: UUID
    source_checksum: Checksum
    captured_by: UUID
    captured_at: AwareDatetime
    size_bytes: Annotated[int, Field(strict=True, ge=1, le=8388608)]


class EvaluationPrivacyOpening(FrozenContract):
    """M1-backed immutable pre-dispatch reference, never a complete-window claim."""

    profile: Literal[
        "gridcrew.evaluation.privacy-opening.v1", "gridcrew.evaluation.privacy-opening.v2"
    ] = "gridcrew.evaluation.privacy-opening.v1"
    run_id: UUID
    scope: AssetScopeContract
    plan_checksum: Checksum
    captured_by: UUID
    captured_at: AwareDatetime
    artifact: PayloadReference
    upload_evidence_id: UUID
    size_bytes: Annotated[int, Field(strict=True, ge=1, le=262144)]
    window_id: UUID | None = Field(default=None, exclude_if=lambda v: v is None)
    process_roster: PrivacySourceReference | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    route_inventory: PrivacySourceReference | None = Field(
        default=None, exclude_if=lambda v: v is None
    )

    @model_validator(mode="after")
    def bound_sources(self) -> Self:
        if self.profile.endswith(".v2") and (
            self.window_id is None or self.process_roster is None or self.route_inventory is None
        ):
            raise ValueError("Native v2 opening requires both pre-dispatch producer origins")
        if self.profile.endswith(".v1") and self.window_id is not None:
            raise ValueError("Historical opening cannot acquire a later native window")
        for name in ("process_roster", "route_inventory"):
            source = getattr(self, name)
            if source is not None and (
                source.kind != name
                or source.scope != self.scope
                or source.captured_at > self.captured_at
            ):
                raise ValueError("Privacy opening source belongs to another scope, kind or time")
        return self


class PrivacySourceMember(FrozenContract):
    # Stable canonical identities, not customer strings or raw evidence values.
    member_id: Checksum
    source_checksum: Checksum | None


# A complete 180-Task native window already admits this many physical records.
# Keep the derived member inventory finite without truncating that accepted source.
# The independent 128 MiB complete-inventory byte bound remains enforced above.
PRIVACY_SOURCE_MAX_MEMBERS = 1048576


class PrivacySourceFaceInventory(FrozenContract):
    face: PrivacySourceFace
    # None means the actual complete expected set cannot yet be derived.
    expected: tuple[PrivacySourceMember, ...] | None = Field(max_length=PRIVACY_SOURCE_MAX_MEMBERS)
    observed: tuple[PrivacySourceMember, ...] = Field(
        default=(), max_length=PRIVACY_SOURCE_MAX_MEMBERS
    )
    missing_member_ids: tuple[Checksum, ...] = Field(
        default=(), max_length=PRIVACY_SOURCE_MAX_MEMBERS
    )
    unexpected_member_ids: tuple[Checksum, ...] = Field(
        default=(), max_length=PRIVACY_SOURCE_MAX_MEMBERS
    )
    differing_member_ids: tuple[Checksum, ...] = Field(
        default=(), max_length=PRIVACY_SOURCE_MAX_MEMBERS
    )
    unavailable_codes: tuple[LogicalKey, ...] = Field(default=(), max_length=32)
    # A zero set requires independently captured complete inventory basis.
    zero_basis_checksums: tuple[Checksum, ...] = Field(default=(), max_length=8)
    status: Literal["inventory_observed", "zero_members_proven", "unavailable"]
    privacy: Literal["not_established"] = "not_established"

    @model_validator(mode="after")
    def actual_difference(self) -> Self:
        for values in (self.expected, self.observed):
            if values is not None and [v.member_id for v in values] != sorted(
                {v.member_id for v in values}
            ):
                raise ValueError("Privacy inventory members must be complete, unique and sorted")
        if tuple(sorted(set(self.unavailable_codes))) != self.unavailable_codes:
            raise ValueError("Privacy inventory gaps must be sorted and unique")
        expected = {m.member_id: m.source_checksum for m in self.expected or ()}
        observed = {m.member_id: m.source_checksum for m in self.observed}
        differences = (
            ((), (), ())
            if self.expected is None
            else (
                tuple(sorted(set(expected) - set(observed))),
                tuple(sorted(set(observed) - set(expected))),
                tuple(
                    sorted(
                        k
                        for k in expected.keys() & observed.keys()
                        if expected[k] is not None and expected[k] != observed[k]
                    )
                ),
            )
        )
        if differences != (
            self.missing_member_ids,
            self.unexpected_member_ids,
            self.differing_member_ids,
        ):
            raise ValueError("Privacy inventory must preserve its actual complete set differences")
        status = (
            "unavailable"
            if self.expected is None or self.unavailable_codes or any(differences)
            else (
                "inventory_observed"
                if self.expected
                else "zero_members_proven"
                if self.zero_basis_checksums
                else "unavailable"
            )
        )
        if self.status != status or (self.zero_basis_checksums and self.expected != ()):
            raise ValueError("Privacy inventory status does not match its original source basis")
        return self


class EvaluationCasePrivacySources(FrozenContract):
    run_id: UUID
    run_checksum: Checksum
    plan_checksum: Checksum
    round_number: Annotated[int, Field(strict=True, ge=1, le=3)]
    case_id: CaseId
    task_id: UUID
    faces: tuple[PrivacySourceFaceInventory, ...] = Field(min_length=17, max_length=17)
    source_checksum: Checksum
    privacy: Literal["not_established"] = "not_established"

    @model_validator(mode="after")
    def all_faces(self) -> Self:
        if tuple(face.face for face in self.faces) != SOURCE_FACES:
            raise ValueError("Every original case requires every fixed privacy source face")
        if (
            privacy_source_checksum(self.model_dump(mode="json", exclude={"source_checksum"}))
            != self.source_checksum
        ):
            raise ValueError("Case privacy sources differ from their full inventory checksum")
        return self


class EvaluationRunPrivacySources(FrozenContract):
    plan: EvaluationPrivacyPlan
    run_checksum: Checksum
    opening: EvaluationPrivacyOpening | None
    cases: tuple[EvaluationCasePrivacySources, ...] = Field(min_length=180, max_length=180)
    compiler_checksum: Checksum
    source_checksum: Checksum
    privacy: Literal["not_established"] = "not_established"

    @model_validator(mode="after")
    def original_assignments(self) -> Self:
        if [(c.round_number, c.case_id, c.task_id) for c in self.cases] != [
            (a.round_number, a.case_id, a.task_id) for a in self.plan.assignments
        ] or any(
            (c.run_id, c.run_checksum, c.plan_checksum)
            != (self.plan.run_id, self.run_checksum, self.plan.checksum)
            for c in self.cases
        ):
            raise ValueError("Privacy sources must retain all original assignments exactly once")
        if self.opening is not None and (
            self.opening.run_id,
            self.opening.scope,
            self.opening.plan_checksum,
        ) != (self.plan.run_id, self.plan.scope, self.plan.checksum):
            raise ValueError("Privacy opening belongs to another immutable source plan")
        if (
            privacy_source_checksum(self.model_dump(mode="json", exclude={"source_checksum"}))
            != self.source_checksum
        ):
            raise ValueError("Run privacy sources differ from their complete inventory checksum")
        return self
