"""Private repair intent facts, bound to the original invalid validation and fenced attempt."""

from typing import Annotated, Literal
from uuid import UUID, uuid5

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.agent_evidence import AgentDecisionEvidenceReference
from gridcrew_contracts.assembly import Checksum, FrozenContract, LogicalKey, non_nil_uuid

REPAIR_KIND = "model_structured_repair_v1"
REPAIR_SOURCE: Literal["gridcrew.model.structured-repair.v1"] = (
    "gridcrew.model.structured-repair.v1"
)
REPAIR_NAMESPACE = UUID("31efb927-d5af-5805-a5eb-8b17ca519cec")
STRUCTURAL_REASONS = frozenset(
    {
        "agent.structure.invalid_json",
        "agent.structure.duplicate_key",
        "agent.structure.nonfinite_number",
        "agent.structure.invalid_unicode",
        "agent.structure.object_required",
        "agent.structure.schema_validation",
    }
)


def repair_evidence_id(tenant: UUID, call_id: UUID, attempt: int) -> UUID:
    return uuid5(REPAIR_NAMESPACE, f"{tenant}:{call_id}:{attempt}")


class ModelRepairDocument(FrozenContract):
    profile: Literal["gridcrew.model.structured-repair.v1"] = REPAIR_SOURCE
    feedback_version: Literal[2] | None = Field(default=None, exclude_if=lambda v: v is None)
    tenant_id: UUID
    task_id: UUID
    call_id: UUID
    attempt: Annotated[int, Field(strict=True, ge=1, le=6)]
    fence: Annotated[int, Field(strict=True, ge=1)]
    request_hash: Checksum
    target_key: LogicalKey
    source: AgentDecisionEvidenceReference = Field(repr=False)
    source_attempt: Annotated[int, Field(strict=True, ge=1, le=6)]
    candidate_checksum: Checksum
    checker_checksum: Checksum
    collector_id: UUID
    bound_at: AwareDatetime

    @model_validator(mode="after")
    def original_failure(self) -> "ModelRepairDocument":
        for field in ("tenant_id", "task_id", "call_id", "collector_id"):
            non_nil_uuid(getattr(self, field), field)
        if (
            self.source.result != "invalid"
            or self.source.call_id != self.call_id
            or self.source.reason_code not in STRUCTURAL_REASONS
            or (
                self.feedback_version is not None
                and self.source.reason_code != "agent.structure.schema_validation"
            )
            or self.source_attempt >= self.attempt
        ):
            raise ValueError("repair needs an earlier structural failure in the same call")
        return self
