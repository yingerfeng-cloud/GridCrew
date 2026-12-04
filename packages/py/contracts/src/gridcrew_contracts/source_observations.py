"""Input-only required observations; neither expected values nor execution authority."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from gridcrew_contracts.assembly import (
    AssetScopeContract,
    Checksum,
    FrozenContract,
    PayloadReference,
    non_nil_uuid,
)
from gridcrew_contracts.document_connector import DocumentReadInput
from gridcrew_contracts.document_facts import DocumentFactsInput, FactLocator

OBSERVATION_REQUEST_ENCODING = "zero-based-user-sources.facts.locators.v1"


class SourceObservationRequirement(FrozenContract):
    artifact: PayloadReference
    document: DocumentReadInput
    locators: tuple[FactLocator, ...] = Field(min_length=1, max_length=16)

    @model_validator(mode="after")
    def exact_source_and_paths(self) -> Self:
        if self.artifact.checksum != self.document.expected_checksum:
            raise ValueError("Observation document and Artifact must pin the same bytes")
        DocumentFactsInput(document=self.document, locators=self.locators)
        return self

    def facts_input(self) -> DocumentFactsInput:
        return DocumentFactsInput(document=self.document, locators=self.locators)


class SourceObservationRequirements(FrozenContract):
    profile: Literal["gridcrew.agent.source-observations.v1"] = (
        "gridcrew.agent.source-observations.v1"
    )
    scope: AssetScopeContract
    task_id: UUID
    request_hash: Checksum
    context_checksum: Checksum
    input_revision: Annotated[int, Field(strict=True, ge=1)]
    items: tuple[SourceObservationRequirement, ...] = Field(max_length=31)

    @model_validator(mode="after")
    def unique_bound_sources(self) -> Self:
        non_nil_uuid(self.task_id, "task_id")
        if len({item.artifact for item in self.items}) != len(self.items) or len(
            {item.document for item in self.items}
        ) != len(self.items):
            raise ValueError("Observation requests require unambiguous complete source identities")
        return self
