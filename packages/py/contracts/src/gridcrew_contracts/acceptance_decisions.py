"""Additional model observations for the versioned platform acceptance profile only."""

from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from gridcrew_contracts.agent_decisions import AgentDecision
from gridcrew_contracts.assembly import Checksum, FrozenContract

AcceptanceIntentKey = Literal["source_cite", "file_verify", "delivery_review"]
AcceptanceMissingKey = Literal["source_version", "artifact_reference", "delivery_receipt"]
ACCEPTANCE_SEMANTIC_PROFILE = "gridcrew.platform.acceptance-semantics.v1"


class AcceptanceDecisionSemantics(FrozenContract):
    profile: Literal["gridcrew.platform.acceptance-semantics.v1"] = (
        "gridcrew.platform.acceptance-semantics.v1"
    )
    catalog_checksum: Checksum
    logical_skill_key: AcceptanceIntentKey | None
    missing_input_keys: tuple[AcceptanceMissingKey, ...] = Field(max_length=3)

    @model_validator(mode="after")
    def unique_missing_keys(self) -> Self:
        if len(set(self.missing_input_keys)) != len(self.missing_input_keys):
            raise ValueError("Acceptance missing-input observations must be unique")
        return self


class AcceptanceAgentDecisionV2(AgentDecision):
    """Model-authored intent and missing-input claims, not authority or evaluation answers."""

    schema_version: Annotated[int, Field(strict=True, ge=2, le=2)] = 2
    semantics: AcceptanceDecisionSemantics

    @model_validator(mode="after")
    def disposition_observations(self) -> Self:
        if (self.disposition == "request_input") != bool(self.semantics.missing_input_keys):
            raise ValueError("Logical missing inputs require an actual input-request proposal")
        if (self.disposition == "execute") != (self.semantics.logical_skill_key is not None):
            raise ValueError("Only execution selects a logical acceptance Skill")
        return self


class AcceptanceAgentDecisionV3(AcceptanceAgentDecisionV2):
    """Logical V3 decision; its explicit wire codec carries native JSON arguments."""

    schema_version: Annotated[int, Field(strict=True, ge=3, le=3)] = 3
