"""Private historical validation sources, separate from live decisions and case scores."""

import hashlib
import json
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, field_validator, model_validator

from gridcrew_contracts.acceptance_decisions import AcceptanceDecisionSemantics
from gridcrew_contracts.agent_evidence import AgentDecisionEvidenceReference
from gridcrew_contracts.assembly import AssetVersionContract, Checksum, FrozenContract, LogicalKey
from gridcrew_contracts.evaluation_messages import EvaluationCaseMessageSources
from gridcrew_contracts.evaluation_models import EvaluationCaseModelSources
from gridcrew_contracts.task_agent import TaskAgentInputRequirement


class HistoricalDecisionSource(FrozenContract):
    reference: AgentDecisionEvidenceReference
    attempt: Annotated[int, Field(strict=True, ge=1, le=6)]
    candidate_checksum: Checksum
    recorded_checker_checksum: Checksum
    recorded_parsed_checksum: Checksum | None
    checked_at: AwareDatetime
    recheck_result: Literal["checked_candidate", "invalid"]
    recheck_reason: LogicalKey
    recheck_parsed_checksum: Checksum | None
    recheck_requires_approval: Annotated[bool, Field(strict=True)] | None
    planned_tool_operations: Annotated[int, Field(strict=True, ge=0, le=4)] | None
    disposition: Literal["execute", "request_input", "request_approval", "handoff", "refuse"] | None
    selected_skill: AssetVersionContract | None
    # Different checker versions stay distinct; rechecking cannot rewrite the old result.
    agrees_with_recorded: Annotated[bool, Field(strict=True)]
    position_source_version: Literal[2, 3, 4, 5] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    semantics: AcceptanceDecisionSemantics | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    input_requirements: tuple[TaskAgentInputRequirement, ...] | None = Field(
        default=None, max_length=8, exclude_if=lambda v: v is None
    )

    @field_validator("position_source_version", mode="before")
    @classmethod
    def strict_source_version(cls, value: object) -> object:
        if value is not None and type(value) is not int:
            raise ValueError("Position source version must be an exact integer")
        return value


class HistoricalRepairSource(FrozenContract):
    evidence_id: UUID
    evidence_checksum: Checksum
    call_id: UUID
    attempt: Annotated[int, Field(strict=True, ge=1, le=6)]
    source: AgentDecisionEvidenceReference
    bound_at: AwareDatetime
    feedback_status: Literal["verified", "not_sent"]


class EvaluationCaseDecisionSources(FrozenContract):
    profile: Literal["gridcrew.evaluation.case-decision-sources.v1"] = (
        "gridcrew.evaluation.case-decision-sources.v1"
    )
    models: EvaluationCaseModelSources
    rechecker_checksum: Checksum
    decisions: tuple[HistoricalDecisionSource, ...] = Field(max_length=64)
    repairs: tuple[HistoricalRepairSource, ...] = Field(max_length=36)
    message_sources: EvaluationCaseMessageSources | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    assessment: Literal["not_scored"] = "not_scored"

    @model_validator(mode="after")
    def original_message_sources(self) -> Self:
        source = self.message_sources
        if source is not None:
            expected = {
                (c.call_id, a.number): (c, a)
                for c in self.models.calls
                for a in c.attempts
                if a.send_checksum is not None
            }
            if (
                source.native_source_checksum != self.models.native_source_checksum
                or source.model_source_checksum
                != hashlib.sha256(
                    json.dumps(
                        self.models.model_dump(mode="json"),
                        ensure_ascii=False,
                        sort_keys=True,
                        separators=(",", ":"),
                        allow_nan=False,
                    ).encode()
                ).hexdigest()
                or {(v.call_id, v.attempt) for v in source.messages} != expected.keys()
            ):
                raise ValueError("Message sources must cover every original physical send")
            for message in source.messages:
                call, attempt = expected[message.call_id, message.attempt]
                captured = attempt.input
                if message.request_hash != call.request_hash or (
                    message.original_input_evidence_id,
                    message.original_messages_checksum,
                ) != (
                    (captured.evidence_id, captured.messages_checksum) if captured else (None, None)
                ):
                    raise ValueError("Message reconstruction belongs to a different original input")
        return self
