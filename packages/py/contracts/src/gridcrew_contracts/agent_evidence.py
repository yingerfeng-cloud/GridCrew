"""Private references and metadata for validation facts; never an execution permit."""

import re
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.agent_decisions import AgentDecisionIdentity
from gridcrew_contracts.assembly import Checksum, FrozenContract, LogicalKey, non_nil_uuid


class ModelCandidateUnavailable(ValueError):
    def __init__(self, reason_code: str) -> None:
        if re.fullmatch(r"[a-z][a-z0-9_.-]{0,127}", reason_code) is None:
            raise ValueError("bounded candidate reason required")
        self.reason_code = reason_code
        super().__init__(reason_code)


class AgentDecisionEvidenceDocument(FrozenContract):
    profile: Literal["gridcrew.agent.decision-validation.v1"] = (
        "gridcrew.agent.decision-validation.v1"
    )
    tenant_id: UUID
    task_id: UUID
    call_id: UUID
    receipt_id: UUID
    receipt_checksum: Checksum
    observation_evidence_id: UUID
    observation_evidence_checksum: Checksum
    input_evidence_id: UUID
    input_evidence_checksum: Checksum
    identity: AgentDecisionIdentity
    request_hash: Checksum
    candidate_checksum: Checksum
    checker_checksum: Checksum
    result: Literal["checked_candidate", "invalid"]
    reason_code: LogicalKey
    parsed_decision_checksum: Checksum | None
    requires_approval: Annotated[bool, Field(strict=True)] | None
    checked_at: AwareDatetime
    body_checksum: Checksum
    body_bytes: Annotated[int, Field(strict=True, ge=1, le=262144)]
    object_key: Annotated[str, Field(min_length=1, max_length=1024)]

    @model_validator(mode="after")
    def validation_facts(self) -> Self:
        for name in (
            "tenant_id",
            "task_id",
            "call_id",
            "receipt_id",
            "observation_evidence_id",
            "input_evidence_id",
        ):
            non_nil_uuid(getattr(self, name), name)
        checked = self.result == "checked_candidate"
        if checked != (self.parsed_decision_checksum is not None) or checked != (
            self.requires_approval is not None
        ):
            raise ValueError("only a checked candidate can describe parsed decision facts")
        if checked != (self.reason_code == "agent.decision.checked_candidate"):
            raise ValueError("validation result differs from its bounded reason")
        return self


class AgentDecisionEvidenceReference(FrozenContract):
    evidence_id: UUID
    evidence_checksum: Checksum
    call_id: UUID
    receipt_id: UUID
    identity: AgentDecisionIdentity
    result: Literal["checked_candidate", "invalid"]
    reason_code: LogicalKey

    @model_validator(mode="after")
    def non_nil_references(self) -> Self:
        for name in ("evidence_id", "call_id", "receipt_id"):
            non_nil_uuid(getattr(self, name), name)
        return self
