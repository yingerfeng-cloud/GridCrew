"""Private original final-acceptance observations; not proof of earlier uploads."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract
from gridcrew_contracts.task_delivery import TaskAgentDeliveryEvidence
from gridcrew_contracts.tool_authorizations import ToolAuthorizationViolation


class HistoricalDeliveryAuthorization(FrozenContract):
    operation_id: UUID
    request_checksum: Checksum
    delivery_checksum: Checksum
    evidence_id: UUID
    evidence_checksum: Checksum
    body_checksum: Checksum
    evaluator_checksum: Checksum
    verifier_checksum: Checksum
    confirmed_at: AwareDatetime
    check_count: Annotated[int, Field(strict=True, ge=1, le=8192)]
    replayed_check_count: Annotated[int, Field(strict=True, ge=0, le=8192)]
    verification: Literal["original_checks_replayed", "unavailable_evaluator"]
    violations: tuple[ToolAuthorizationViolation, ...] = Field(default=(), max_length=5)
    full_source_reads: Literal["not_established"] = "not_established"
    earlier_artifact_upload: Literal["not_established"] = "not_established"
    full_privacy_and_scope: Literal["not_established"] = "not_established"

    @model_validator(mode="after")
    def exact_replay(self) -> Self:
        if (
            tuple(sorted(set(self.violations))) != self.violations
            or self.replayed_check_count
            != (self.check_count if self.verification == "original_checks_replayed" else 0)
            or (self.verification == "unavailable_evaluator" and self.violations)
        ):
            raise ValueError("Delivery replay must retain complete counts and unknowns")
        return self


class HistoricalDeliveryAuthorizationEntry(FrozenContract):
    operation_id: UUID
    operation_checksum: Checksum
    compensated_without_attempt: bool = Field(
        default=False, strict=True, exclude_if=lambda value: not value
    )
    delivery: TaskAgentDeliveryEvidence | None = Field(default=None, repr=False)
    authorization: HistoricalDeliveryAuthorization | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class HistoricalDeliveryAuthorizationInventory(FrozenContract):
    profile: Literal["gridcrew.evaluation.delivery-authorizations.v1"] = (
        "gridcrew.evaluation.delivery-authorizations.v1"
    )
    task_id: UUID
    native_source_checksum: Checksum
    sql_source_checksum: Checksum
    verifier_checksum: Checksum
    # The original architecture has exactly one deterministic agent_delivery per Task.
    entries: tuple[HistoricalDeliveryAuthorizationEntry, ...] = Field(max_length=1)
    evidence_ids: tuple[UUID, ...] = Field(max_length=1)
    database_inventory: Literal["complete_bounded_inventory"] = "complete_bounded_inventory"
    full_privacy_and_scope: Literal["not_established"] = "not_established"

    @model_validator(mode="after")
    def complete_relation(self) -> Self:
        actual = tuple(e.authorization.evidence_id for e in self.entries if e.authorization)
        if set(actual) != set(self.evidence_ids) or len(actual) != len(self.evidence_ids):
            raise ValueError("Delivery inventory must retain its exact original authorizations")
        for entry in self.entries:
            if entry.compensated_without_attempt and (
                entry.delivery is not None or entry.authorization is not None
            ):
                raise ValueError("An unattempted delivery cannot have a delivery receipt")
            if entry.authorization is not None and (
                entry.delivery is None
                or entry.delivery.original_authorization is None
                or entry.operation_id != entry.authorization.operation_id
                or entry.delivery.operation_id != entry.operation_id
                or entry.delivery.original_authorization.evidence_id
                != entry.authorization.evidence_id
                or entry.delivery.original_authorization.evidence_checksum
                != entry.authorization.evidence_checksum
            ):
                raise ValueError("Delivery authorization has no exact original publication")
        return self
