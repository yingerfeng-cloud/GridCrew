"""Controlled platform blueprints without implicit permission grants."""

from __future__ import annotations

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract, non_nil_uuid

type PositionKey = Literal["source_cite", "file_verify", "delivery_review"]
type Boundary = Annotated[str, Field(min_length=1, max_length=1000)]


class PlatformPositionSource(FrozenContract):
    key: PositionKey
    version: Literal[1, 2, 3, 4, 5, 6] = 1
    checksum: Checksum

    @field_validator("version", mode="before")
    @classmethod
    def strict_version(cls, value: object) -> object:
        if type(value) is not int:
            raise ValueError("platform source version must be an integer")
        return value


class PositionCapabilityRequirement(FrozenContract):
    kind: Literal["skill", "tool"]
    binding_id: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_.-]{0,127}$")]
    purpose: Literal["normal", "isolated_approval_test"]
    required: bool


class PositionBlueprint(FrozenContract):
    schema_version: Literal[1] = 1
    platform_source: PlatformPositionSource
    prohibited_goals: tuple[Boundary, ...] = Field(min_length=1, max_length=64)
    escalation_rules: tuple[Boundary, ...] = Field(min_length=1, max_length=32)
    capability_requirements: tuple[PositionCapabilityRequirement, ...] = Field(
        min_length=1, max_length=16
    )
    data_classification: Literal["synthetic_non_sensitive"] = "synthetic_non_sensitive"
    maximum_normal_autonomy: Literal[2] = 2
    isolated_write_requires_approval: Literal[True] = True
    grants_permissions: Literal[False] = False

    @model_validator(mode="after")
    def bounded_blueprint(self) -> Self:
        texts = (*self.prohibited_goals, *self.escalation_rules)
        if any(v != v.strip() for v in texts):
            raise ValueError("position boundaries must be trimmed")
        keys = [(v.kind, v.binding_id, v.purpose) for v in self.capability_requirements]
        if len(keys) != len(set(keys)):
            raise ValueError("duplicate capability requirements")
        return self


class PlatformPositionTemplate(FrozenContract):
    key: PositionKey
    version: Literal[1, 2, 3, 4, 5, 6] = 1
    name: Annotated[str, Field(min_length=1, max_length=256)]
    responsibilities: tuple[Boundary, ...] = Field(min_length=1, max_length=64)
    prohibited_goals: tuple[Boundary, ...] = Field(min_length=1, max_length=64)
    escalation_rules: tuple[Boundary, ...] = Field(min_length=1, max_length=32)
    capability_requirements: tuple[PositionCapabilityRequirement, ...] = Field(
        min_length=1, max_length=16
    )
    checksum: Checksum

    @field_validator("version", mode="before")
    @classmethod
    def strict_version(cls, value: object) -> object:
        if type(value) is not int:
            raise ValueError("platform template version must be an integer")
        return value


class PlatformPositionTemplateList(FrozenContract):
    items: tuple[PlatformPositionTemplate, ...]


class ImportPlatformPositionTemplateRequest(FrozenContract):
    source: PlatformPositionSource
    business_key: Annotated[str, Field(min_length=1, max_length=128)]
    reason: Annotated[str, Field(min_length=1, max_length=512)]


class PositionTemplateImportReceipt(FrozenContract):
    template_id: UUID
    tenant_id: UUID
    version: Annotated[int, Field(strict=True, ge=1, le=2147483647)]
    checksum: Checksum
    platform_source: PlatformPositionSource

    @model_validator(mode="after")
    def valid_identity(self) -> Self:
        non_nil_uuid(self.template_id, "template_id")
        non_nil_uuid(self.tenant_id, "tenant_id")
        return self
