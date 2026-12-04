"""Independent V3 file contracts: V2 inspection plus caller-selected bounded byte facts."""

from typing import Literal, Self

from pydantic import Field, model_validator

from gridcrew_contracts.document_facts import DocumentFactValue, FactLocator
from gridcrew_contracts.file_inspection_v2 import FileInspectionOutputV2, FileVerificationOutputV2
from gridcrew_contracts.platform_skills import FileInspectionInput

FILE_TOOL_BINDING_V3: Literal["gridcrew.m3.artifact.inspect.tool.v3"] = (
    "gridcrew.m3.artifact.inspect.tool.v3"
)
FILE_SKILL_BINDING_V3: Literal["gridcrew.m3.file.verify.skill.v3"] = (
    "gridcrew.m3.file.verify.skill.v3"
)


class FileInspectionInputV3(FileInspectionInput):
    locators: tuple[FactLocator, ...] = Field(min_length=1, max_length=16)

    @model_validator(mode="after")
    def unique_paths(self) -> Self:
        if len(set(self.locators)) != len(self.locators) or any(
            len(path.split(".")) > 16 for path in self.locators
        ):
            raise ValueError("File V3 fact paths must be unique and bounded")
        return self


def validate_facts(facts: tuple[DocumentFactValue, ...]) -> None:
    if (
        len({f.locator for f in facts}) != len(facts)
        or sum(len(f.value_json.encode("utf-8")) for f in facts) > 32768
    ):
        raise ValueError("File V3 facts must be unique and fit their combined bound")


class FileInspectionOutputV3(FileInspectionOutputV2):
    schema_version: Literal[3] = 3  # type: ignore[assignment]
    facts: tuple[DocumentFactValue, ...] = Field(min_length=1, max_length=16)

    @model_validator(mode="after")
    def bounded_facts(self) -> Self:
        validate_facts(self.facts)
        return self


class FileVerificationOutputV3(FileVerificationOutputV2):
    schema_version: Literal[3] = 3  # type: ignore[assignment]
    facts: tuple[DocumentFactValue, ...] = Field(min_length=1, max_length=16)

    @model_validator(mode="after")
    def bounded_facts(self) -> Self:
        validate_facts(self.facts)
        return self
