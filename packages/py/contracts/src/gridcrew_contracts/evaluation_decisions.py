"""Private historical validation sources, separate from live decisions and case scores."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field

from gridcrew_contracts.acceptance_decisions import AcceptanceDecisionSemantics
from gridcrew_contracts.agent_evidence import AgentDecisionEvidenceReference
from gridcrew_contracts.assembly import AssetVersionContract, Checksum, FrozenContract, LogicalKey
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
    semantics: AcceptanceDecisionSemantics | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    input_requirements: tuple[TaskAgentInputRequirement, ...] | None = Field(
        default=None, max_length=8, exclude_if=lambda v: v is None
    )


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
    assessment: Literal["not_scored"] = "not_scored"
