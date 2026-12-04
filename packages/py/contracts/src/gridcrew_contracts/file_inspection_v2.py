"""Versioned file-byte observations; collection sizes come from parsed bytes only."""

from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from gridcrew_contracts.assembly import FrozenContract, PayloadReference
from gridcrew_contracts.platform_skills import VerificationCheck

FILE_TOOL_BINDING_V2: Literal["gridcrew.m3.artifact.inspect.tool.v2"] = (
    "gridcrew.m3.artifact.inspect.tool.v2"
)
FILE_SKILL_BINDING_V2: Literal["gridcrew.m3.file.verify.skill.v2"] = (
    "gridcrew.m3.file.verify.skill.v2"
)
RecordCount = Annotated[int, Field(strict=True, ge=0, le=65536)]


class FileInspectionOutputV2(FrozenContract):
    schema_version: Literal[2] = 2
    artifact: PayloadReference
    media_type: Literal["text/plain", "application/json"]
    size_bytes: Annotated[int, Field(strict=True, ge=1, le=65536)]
    character_count: Annotated[int, Field(strict=True, ge=1, le=65536)]
    line_count: Annotated[int, Field(strict=True, ge=1, le=65536)]
    json_valid: Annotated[bool, Field(strict=True)] | None
    # len(root) for a root list, else len(root["records"]) if it is a list.
    # Null means there is no such collection; an empty collection has count zero.
    record_count: RecordCount | None

    @model_validator(mode="after")
    def actual_format(self) -> Self:
        if (self.media_type == "application/json" and self.json_valid is not True) or (
            self.media_type == "text/plain"
            and (self.json_valid is not None or self.record_count is not None)
        ):
            raise ValueError("File observations must match their actual parsed media type")
        if not self.line_count <= self.character_count <= self.size_bytes:
            raise ValueError("File observation lengths must describe the same bytes")
        return self


class FileVerificationOutputV2(FrozenContract):
    schema_version: Literal[2] = 2
    artifact: PayloadReference
    result: Literal["verified"] = "verified"
    media_type: Literal["text/plain", "application/json"]
    size_bytes: Annotated[int, Field(strict=True, ge=1, le=65536)]
    line_count: Annotated[int, Field(strict=True, ge=1, le=65536)]
    checks: tuple[VerificationCheck, ...] = Field(min_length=5, max_length=6)
    record_count: RecordCount | None

    @model_validator(mode="after")
    def actual_format(self) -> Self:
        expected: tuple[VerificationCheck, ...] = (
            "version",
            "sha256",
            "size",
            "media_type",
            "utf8",
        )
        if self.media_type == "application/json":
            expected = (*expected, "json")
        if self.checks != expected or (
            self.media_type == "text/plain" and self.record_count is not None
        ):
            raise ValueError("Verified file facts require their actual format checks")
        return self
