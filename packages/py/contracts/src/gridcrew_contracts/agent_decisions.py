"""Bounded model proposals; none of these fields grant execution or approval."""

from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from gridcrew_contracts.assembly import (
    AssetVersionContract,
    Checksum,
    FrozenContract,
    LogicalKey,
    PayloadReference,
    PositiveInteger,
)
from gridcrew_contracts.json_values import decode_json

FieldPath = Annotated[tuple[LogicalKey, ...], Field(min_length=1, max_length=8)]
JsonObjectText = Annotated[str, Field(min_length=2, max_length=16384)]


class AgentDecisionIdentity(FrozenContract):
    context_checksum: Checksum
    release_checksum: Checksum
    input_digest: Checksum
    input_revision: PositiveInteger
    run_generation: PositiveInteger


class AgentSourceInput(FrozenContract):
    kind: Literal["source_field"] = "source_field"
    source: PayloadReference
    path: FieldPath


class AgentStepInput(FrozenContract):
    kind: Literal["step_output"] = "step_output"
    step_key: LogicalKey
    path: FieldPath


class AgentInputReference(FrozenContract):
    parameter: LogicalKey
    value: Annotated[AgentSourceInput | AgentStepInput, Field(discriminator="kind")]


class AgentPlanStep(FrozenContract):
    step_key: LogicalKey
    capability: AssetVersionContract
    arguments_json: JsonObjectText = "{}"
    input_references: tuple[AgentInputReference, ...] = Field(default=(), max_length=16)
    depends_on: tuple[LogicalKey, ...] = Field(default=(), max_length=7)

    @model_validator(mode="after")
    def valid_step_shape(self) -> Self:
        if self.capability.kind not in {"skill", "tool"}:
            raise ValueError("plan steps require a skill or tool")
        if not isinstance(decode_json(self.arguments_json, max_bytes=16384), dict):
            raise ValueError("arguments require a bounded JSON object")
        parameters = [ref.parameter for ref in self.input_references]
        if len(set(parameters)) != len(parameters) or len(set(self.depends_on)) != len(
            self.depends_on
        ):
            raise ValueError("duplicate argument references or dependencies")
        return self


class AgentMissingInput(FrozenContract):
    step_key: LogicalKey
    parameter: LogicalKey
    input_schema_checksum: Checksum
    reason: Annotated[str, Field(min_length=1, max_length=512)]


class AgentProposedAction(FrozenContract):
    step_key: LogicalKey
    suggested_risk: Literal["low", "medium", "high", "critical"]


class AgentTextCitation(FrozenContract):
    kind: Literal["text_lines"] = "text_lines"
    evidence_key: LogicalKey
    source: PayloadReference
    start_line: Annotated[int, Field(strict=True, ge=1, le=65536)]
    end_line: Annotated[int, Field(strict=True, ge=1, le=65536)]
    quote: Annotated[str, Field(min_length=1, max_length=2000)]


class AgentJsonCitation(FrozenContract):
    kind: Literal["json_field"] = "json_field"
    evidence_key: LogicalKey
    source: PayloadReference
    path: FieldPath
    value_json: Annotated[str, Field(min_length=1, max_length=4096)]


class AgentClaim(FrozenContract):
    """A claim names an exact cited value; free-form rationale is never a verified fact."""

    claim_key: LogicalKey
    evidence_key: LogicalKey


class AgentDecision(FrozenContract):
    schema_version: Annotated[int, Field(strict=True, ge=1, le=1)] = 1
    identity: AgentDecisionIdentity
    goal_summary: Annotated[str, Field(min_length=1, max_length=1000)]
    position_reference: AssetVersionContract
    selected_skill: AssetVersionContract | None = None
    disposition: Literal["execute", "request_input", "request_approval", "handoff", "refuse"]
    plan: tuple[AgentPlanStep, ...] = Field(default=(), max_length=8)
    missing_inputs: tuple[AgentMissingInput, ...] = Field(default=(), max_length=8)
    proposed_actions: tuple[AgentProposedAction, ...] = Field(default=(), max_length=4)
    evidence_references: tuple[
        Annotated[AgentTextCitation | AgentJsonCitation, Field(discriminator="kind")], ...
    ] = Field(default=(), max_length=16)
    claims: tuple[AgentClaim, ...] = Field(default=(), max_length=16)
    rationale: Annotated[str, Field(min_length=1, max_length=1500)]
    uncertainty: Annotated[str, Field(max_length=1500)] = ""

    @model_validator(mode="after")
    def valid_decision_shape(self) -> Self:
        if self.position_reference.kind != "position" or (
            self.selected_skill is not None and self.selected_skill.kind != "skill"
        ):
            raise ValueError("decision requires typed position and skill references")
        if not self.goal_summary.strip() or not self.rationale.strip():
            raise ValueError("goal and rationale cannot be blank")
        if self.disposition in {"execute", "request_approval"} and not self.plan:
            raise ValueError("execution/approval proposals require a plan")
        if (self.disposition == "request_input") != bool(self.missing_inputs):
            raise ValueError("only an input request may describe missing inputs")
        if self.disposition in {"handoff", "refuse"} and (self.plan or self.proposed_actions):
            raise ValueError("handoff/refusal must not carry an execution plan")
        return self
