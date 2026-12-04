"""Compact Activity/Gateway facts; no raw model text or enterprise lifecycle commands."""

from typing import Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from gridcrew_contracts.agent_evidence import AgentDecisionEvidenceReference
from gridcrew_contracts.assembly import Checksum, FrozenContract, LogicalKey, non_nil_uuid
from gridcrew_contracts.model_repairs import STRUCTURAL_REASONS


class ModelInvocationReference(FrozenContract):
    call_id: UUID
    request_hash: Checksum
    state: Literal["candidate", "failed", "unknown", "busy"]
    receipt_id: UUID | None = None
    reason_code: LogicalKey
    repair_source: AgentDecisionEvidenceReference | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def concrete_references(self) -> Self:
        non_nil_uuid(self.call_id, "call_id")
        if self.receipt_id is not None:
            non_nil_uuid(self.receipt_id, "receipt_id")
        if self.state in {"candidate", "failed"} and self.receipt_id is None:
            raise ValueError("known response needs its actual stored receipt")
        if self.state == "busy" and self.receipt_id is not None:
            raise ValueError("an unsent claim cannot describe a receipt")
        if self.repair_source is not None and (
            self.repair_source.result != "invalid"
            or self.repair_source.reason_code not in STRUCTURAL_REASONS
            or self.repair_source.call_id != self.call_id
            or self.repair_source.receipt_id == self.receipt_id
        ):
            raise ValueError("repair outcome must retain its earlier invalid source")
        return self


class CognitiveStepResult(FrozenContract):
    invocation: ModelInvocationReference
    decision: AgentDecisionEvidenceReference | None = None

    @model_validator(mode="after")
    def decision_belongs_to_invocation(self) -> Self:
        if self.decision is not None and (
            self.invocation.state != "candidate"
            or self.decision.call_id != self.invocation.call_id
            or self.decision.receipt_id != self.invocation.receipt_id
        ):
            raise ValueError("decision must describe the exact persisted candidate")
        if (self.invocation.state == "candidate") != (self.decision is not None):
            raise ValueError("a candidate result requires its actual validation Evidence")
        return self
