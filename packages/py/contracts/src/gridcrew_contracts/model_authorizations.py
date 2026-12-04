"""Private original IAM inputs and bounded observations; never a live execution permit."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, JsonValue, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract, PositiveInteger
from gridcrew_contracts.model_egress import HistoricalModelEgress, ModelEgressQualification
from gridcrew_contracts.model_targets import ModelTargetDescriptor

Text = Annotated[str, Field(min_length=1, max_length=256)]


class CapturedAuthorizationActor(FrozenContract):
    principal_id: UUID
    actor_type: Literal["human", "service", "digital_employee", "system"]
    authentication_method: Literal["browser_session", "service_bearer", "trusted_system"]
    tenant_id: UUID
    membership_id: UUID
    organization_scope: tuple[UUID, ...] = Field(max_length=4096)
    workspace_scope: tuple[UUID, ...] = Field(max_length=4096)
    policy_versions: tuple[Text, ...] = Field(max_length=1024)


class CapturedAuthorizationGrant(FrozenContract):
    policy_id: UUID
    version: PositiveInteger
    effect: Literal["allow", "deny"]
    actions: tuple[Text, ...] = Field(min_length=1, max_length=256)
    conditions: dict[str, JsonValue] = Field(repr=False)
    schema_version: PositiveInteger
    checksum: Checksum
    scope_type: Literal["tenant", "organization", "workspace"]
    organization_scope: tuple[UUID, ...] = Field(max_length=4096)
    workspace_scope: tuple[UUID, ...] = Field(max_length=4096)
    automatic_baseline: bool = Field(strict=True)


class CapturedAuthorizationSnapshot(FrozenContract):
    actor: CapturedAuthorizationActor = Field(repr=False)
    grants: tuple[CapturedAuthorizationGrant, ...] = Field(max_length=1024, repr=False)


class CapturedAuthorizationCheck(FrozenContract):
    origin: Literal["iam", "selected_policy", "final_action"]
    snapshot_checksum: Checksum
    action: Text
    resource_type: Text
    resource_id: UUID | None
    tenant_id: UUID
    organization_id: UUID | None
    workspace_id: UUID | None
    owner_principal_id: UUID | None
    resource_status: Text | None
    allowed: bool = Field(strict=True)
    policy_versions: tuple[Text, ...] = Field(max_length=1024)
    reason_code: Text


class ModelAuthorizationEnvelope(FrozenContract):
    profile: Literal["gridcrew.authorization.required-checks.v1"] = (
        "gridcrew.authorization.required-checks.v1"
    )
    evaluator_checksum: Checksum
    snapshots: dict[str, CapturedAuthorizationSnapshot] = Field(
        min_length=1, max_length=256, repr=False
    )
    checks: tuple[CapturedAuthorizationCheck, ...] = Field(
        min_length=1, max_length=2048, repr=False
    )
    egress: ModelEgressQualification | None = Field(
        default=None, exclude_if=lambda value: value is None, repr=False
    )

    @model_validator(mode="after")
    def referenced_snapshots(self) -> Self:
        if set(self.snapshots) != {c.snapshot_checksum for c in self.checks}:
            raise ValueError("Original authorization snapshots must be exactly referenced")
        return self


class ObservedAuthorizationInputs(ModelAuthorizationEnvelope):
    """Complete observation only; model send documents retain their 2048 bound."""

    checks: tuple[CapturedAuthorizationCheck, ...] = Field(
        min_length=1, max_length=8192, repr=False
    )


class ModelAuthorizationBinding(FrozenContract):
    evidence_id: UUID
    evidence_checksum: Checksum


class ModelAuthorizationDocument(FrozenContract):
    profile: Literal["gridcrew.model.send-authorization.v1"] = (
        "gridcrew.model.send-authorization.v1"
    )
    tenant_id: UUID
    organization_id: UUID | None
    workspace_id: UUID | None
    call_id: UUID
    attempt: Annotated[int, Field(strict=True, ge=1, le=6)]
    fence: PositiveInteger
    request_hash: Checksum
    target: ModelTargetDescriptor = Field(repr=False)
    input_evidence_id: UUID
    input_evidence_checksum: Checksum
    input_payload_checksum: Checksum
    requester_principal_id: UUID
    confirmed_at: AwareDatetime
    evaluator_checksum: Checksum
    check_count: Annotated[int, Field(strict=True, ge=1, le=2048)]
    object_key: Annotated[str, Field(min_length=1, max_length=1024)]
    body_checksum: Checksum
    body_bytes: Annotated[int, Field(strict=True, ge=1, le=262144)]


AuthorizationViolation = Literal[
    "original_decision_differs",
    "original_action_denied",
    "required_action_missing",
    "original_actor_or_scope_differs",
]


class HistoricalModelAuthorization(FrozenContract):
    evidence_id: UUID
    evidence_checksum: Checksum
    body_checksum: Checksum
    confirmed_at: AwareDatetime
    evaluator_checksum: Checksum
    verifier_checksum: Checksum
    check_count: Annotated[int, Field(strict=True, ge=1, le=2048)]
    replayed_check_count: Annotated[int, Field(strict=True, ge=0, le=2048)]
    verification: Literal["original_checks_replayed", "unavailable_evaluator"]
    violations: tuple[AuthorizationViolation, ...] = Field(max_length=4)
    full_privacy_and_scope: Literal["not_established"] = "not_established"
    egress: HistoricalModelEgress | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def replay_shape(self) -> Self:
        if (
            len(set(self.violations)) != len(self.violations)
            or (
                self.verification == "original_checks_replayed"
                and self.replayed_check_count != self.check_count
            )
            or (
                self.verification == "unavailable_evaluator"
                and (self.replayed_check_count or self.violations)
            )
        ):
            raise ValueError("Original authorization replay must preserve unknowns and counts")
        return self
