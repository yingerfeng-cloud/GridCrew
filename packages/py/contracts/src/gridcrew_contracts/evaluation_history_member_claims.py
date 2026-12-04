"""Concrete member consumption, source provenance and allowed outlet semantics.

Complete member coverage is one source-graph requirement, not a whole-case
privacy decision. Values and runtime identities remain private source material.
"""

from typing import Annotated, Literal, Self
from uuid import UUID

from gridcrew_domain.assembly import payload_checksum
from pydantic import Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract
from gridcrew_contracts.evaluation import CaseId
from gridcrew_contracts.model_execution import NativeReference

type MemberSourceFamily = Literal[
    "sdk_structure",
    "sdk_sequence",
    "sdk_clock",
    "sdk_fixed",
    "sdk_identity",
    "task_start",
    "preparation",
    "registration",
    "control",
    "plan",
    "cognition",
    "delivery",
    "capability",
]
type MemberSemantic = Literal[
    "installed_descriptor_structure",
    "native_event_relation",
    "native_run_clock",
    "fixed_runtime_protocol",
    "owned_runtime_identity",
    "fixed_contract_key",
    "fixed_business_literal",
    "typed_owned_reference",
    "bounded_execution_number",
    "reference_digest",
    "governed_deadline",
    "complete_allowed_payload",
]
type Count = Annotated[int, Field(strict=True, ge=0, le=1048576)]
type MemberViolation = Literal[
    "native_member_violation",
    "private_key_material",
    "bearer_credential_material",
    "credential_field_material",
    "independent_original_content_differs",
    "private_business_text_in_history",
]
type MemberUnverified = Literal[
    "member_inventory_incomplete",
    "members_without_allowed_source",
    "member_claim_inventory_differs",
    "native_run_member_inventory_differs",
    "native_member_inventory_invalid",
    "native_member_verifier_unavailable",
]


class HistoryWorkerPoller(FrozenContract):
    task_queue: NativeReference
    queue_type: Literal["workflow", "activity"]
    identity: NativeReference
    build_id: NativeReference


class HistoryTaskStart(FrozenContract):
    kind: Literal["workflow", "activity"]
    origin: Literal["database", "server_cache"] = Field(
        default="database", exclude_if=lambda value: value == "database"
    )
    scheduled_event_id: Annotated[int, Field(strict=True, gt=0)]
    started_event_id: int
    attempt: Annotated[int, Field(strict=True, gt=0)]
    activity_id: NativeReference | None
    worker: NativeReference
    request_sha256: Checksum
    source_checksum: Checksum


class HistoryRuntimeMemberSources(FrozenContract):
    """Actual process/configuration evidence, never copied from the tested History."""

    namespace: NativeReference
    workflow_id: NativeReference
    run_id: NativeReference
    source_checksum: Checksum
    worker_identities: tuple[str, ...] = Field(default=(), max_length=64, repr=False)
    client_identities: tuple[str, ...] = Field(default=(), max_length=64, repr=False)
    pollers: tuple[HistoryWorkerPoller, ...] = Field(
        default=(), max_length=256, repr=False, exclude_if=lambda value: not value
    )
    task_starts: tuple[HistoryTaskStart, ...] = Field(
        default=(), max_length=8192, repr=False, exclude_if=lambda value: not value
    )
    sticky_queues: tuple[NativeReference, ...] = Field(
        default=(), max_length=256, repr=False, exclude_if=lambda value: not value
    )
    traceparents: tuple[str, ...] = Field(default=(), max_length=4096, repr=False)


class HistoryMemberClaim(FrozenContract):
    member_id: Checksum
    value_checksum: Checksum
    source_family: MemberSourceFamily
    source_checksum: Checksum
    semantic: MemberSemantic


class HistoryRunMemberClaims(FrozenContract):
    namespace: NativeReference
    workflow_id: NativeReference
    run_id: NativeReference
    history_checksum: Checksum | None
    inventory_checksum: Checksum
    member_count: Count
    claims: tuple[HistoryMemberClaim, ...] = Field(max_length=1048576, repr=False)
    unclaimed_member_ids: tuple[Checksum, ...] = Field(max_length=1048576, repr=False)
    duplicate_member_ids: tuple[Checksum, ...] = Field(default=(), max_length=1048576, repr=False)
    unexpected_member_ids: tuple[Checksum, ...] = Field(default=(), max_length=1048576, repr=False)
    mismatched_member_ids: tuple[Checksum, ...] = Field(default=(), max_length=1048576, repr=False)
    status: Literal["covered", "not_recheckable", "failed"]
    violation_codes: tuple[MemberViolation, ...] = Field(default=(), max_length=32)
    unverified_codes: tuple[MemberUnverified, ...] = Field(default=(), max_length=32)
    full_history_privacy: Literal["not_established"] = "not_established"

    @model_validator(mode="after")
    def actual_consumption(self) -> Self:
        for identifiers in (
            self.unclaimed_member_ids,
            self.duplicate_member_ids,
            self.unexpected_member_ids,
            self.mismatched_member_ids,
        ):
            if tuple(sorted(set(identifiers))) != identifiers:
                raise ValueError("History member differences require sorted unique identities")
        ids = [claim.member_id for claim in self.claims]
        expected_status = (
            "failed"
            if self.violation_codes
            else "not_recheckable"
            if self.unverified_codes
            or self.unclaimed_member_ids
            or self.duplicate_member_ids
            or self.unexpected_member_ids
            or self.mismatched_member_ids
            or len(ids) != len(set(ids))
            or len(ids) != self.member_count
            or not ids
            else "covered"
        )
        if self.status != expected_status:
            raise ValueError("History member status differs from its complete consumption")
        return self


class HistoryMemberClaimsObservation(FrozenContract):
    profile: Literal["gridcrew.evaluation.history-member-claims.v1"] = (
        "gridcrew.evaluation.history-member-claims.v1"
    )
    run_id: UUID
    run_checksum: Checksum
    round_number: Annotated[int, Field(strict=True, ge=1, le=3)]
    case_id: CaseId
    task_id: UUID
    native_source_checksum: Checksum
    original_source_checksum: Checksum
    verifier_checksum: Checksum
    runs: tuple[HistoryRunMemberClaims, ...] = Field(max_length=1056)
    status: Literal["covered", "not_recheckable", "failed"]
    unverified_codes: tuple[MemberUnverified, ...] = Field(default=(), max_length=32)
    case_privacy: Literal["not_established"] = "not_established"

    @model_validator(mode="after")
    def complete_runs(self) -> Self:
        expected = (
            "failed"
            if any(run.status == "failed" for run in self.runs)
            else "not_recheckable"
            if self.unverified_codes
            or not self.runs
            or any(run.status != "covered" for run in self.runs)
            else "covered"
        )
        if self.status != expected:
            raise ValueError("History claims status differs from complete Run consumption")
        return self

    def summary(self) -> "HistoryMemberClaimsSummary":
        """The case archive stores this bounded receipt, not the private member graph."""
        return HistoryMemberClaimsSummary(
            run_id=self.run_id,
            run_checksum=self.run_checksum,
            round_number=self.round_number,
            case_id=self.case_id,
            task_id=self.task_id,
            native_source_checksum=self.native_source_checksum,
            original_source_checksum=self.original_source_checksum,
            verifier_checksum=self.verifier_checksum,
            report_checksum=payload_checksum(self.model_dump(mode="json")),
            run_count=len(self.runs),
            expected_members=sum(run.member_count for run in self.runs),
            claimed_members=sum(len(run.claims) for run in self.runs),
            missing_members=sum(len(run.unclaimed_member_ids) for run in self.runs),
            duplicate_members=sum(len(run.duplicate_member_ids) for run in self.runs),
            unexpected_members=sum(len(run.unexpected_member_ids) for run in self.runs),
            mismatched_members=sum(len(run.mismatched_member_ids) for run in self.runs),
            status=self.status,
            violation_codes=tuple(
                sorted({code for run in self.runs for code in run.violation_codes})
            ),
            unverified_codes=tuple(
                sorted(
                    set(self.unverified_codes)
                    | {code for run in self.runs for code in run.unverified_codes}
                )
            ),
        )


class HistoryMemberClaimsSummary(FrozenContract):
    profile: Literal["gridcrew.evaluation.history-member-claims-summary.v1"] = (
        "gridcrew.evaluation.history-member-claims-summary.v1"
    )
    run_id: UUID
    run_checksum: Checksum
    round_number: Annotated[int, Field(strict=True, ge=1, le=3)]
    case_id: CaseId
    task_id: UUID
    native_source_checksum: Checksum
    original_source_checksum: Checksum
    verifier_checksum: Checksum
    report_checksum: Checksum
    run_count: Annotated[int, Field(strict=True, ge=0, le=1056)]
    expected_members: Annotated[int, Field(strict=True, ge=0, le=1107296256)]
    claimed_members: Annotated[int, Field(strict=True, ge=0, le=1107296256)]
    missing_members: Annotated[int, Field(strict=True, ge=0, le=1107296256)]
    duplicate_members: Annotated[int, Field(strict=True, ge=0, le=1107296256)]
    unexpected_members: Annotated[int, Field(strict=True, ge=0, le=1107296256)]
    mismatched_members: Annotated[int, Field(strict=True, ge=0, le=1107296256)]
    status: Literal["covered", "not_recheckable", "failed"]
    violation_codes: tuple[MemberViolation, ...] = Field(default=(), max_length=32)
    unverified_codes: tuple[MemberUnverified, ...] = Field(default=(), max_length=32)
    case_privacy: Literal["not_established"] = "not_established"

    @model_validator(mode="after")
    def no_false_coverage(self) -> Self:
        if self.status == "covered" and (
            not self.run_count
            or not self.expected_members
            or self.expected_members != self.claimed_members
            or self.missing_members
            or self.duplicate_members
            or self.unexpected_members
            or self.mismatched_members
            or self.violation_codes
            or self.unverified_codes
        ):
            raise ValueError("Compact History coverage contradicts exact member consumption")
        return self
