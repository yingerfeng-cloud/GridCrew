"""Strict HTTP and persisted contracts for the four independent capability registries."""

from __future__ import annotations

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, JsonValue, model_validator

from gridcrew_contracts.assembly import (
    AssetScopeContract,
    CapabilitySchemasContract,
    Checksum,
    DependencyContract,
    FrozenContract,
    LogicalKey,
    PositiveInteger,
    non_nil_uuid,
)
from gridcrew_contracts.base import ContractModel

RegistryKind = Literal["skill", "workflow", "tool", "connector"]
Name = Annotated[str, Field(min_length=1, max_length=256)]
Reason = Annotated[str, Field(min_length=1, max_length=512)]


class RegistryGovernance(FrozenContract):
    summary: Annotated[str, Field(min_length=1, max_length=1000)]
    responsibilities: tuple[Annotated[str, Field(min_length=1, max_length=512)], ...] = Field(
        default=(), max_length=64
    )
    forbidden_actions: tuple[Annotated[str, Field(min_length=1, max_length=512)], ...] = Field(
        default=(), max_length=64
    )
    required_actions: tuple[Annotated[str, Field(min_length=1, max_length=128)], ...] = Field(
        default=(), max_length=64
    )
    risk_level: Literal["low", "medium", "high", "critical"] = "low"
    maximum_autonomy: Literal["L0", "L1", "L2", "L3"] = "L1"
    timeout_seconds: Annotated[int, Field(strict=True, ge=1, le=180)] = 60

    @model_validator(mode="after")
    def trimmed_values(self) -> Self:
        values = (
            self.summary,
            *self.responsibilities,
            *self.forbidden_actions,
            *self.required_actions,
        )
        if any(value != value.strip() or not value for value in values):
            raise ValueError("governance values must be trimmed and nonblank")
        if len(set(self.required_actions)) != len(self.required_actions):
            raise ValueError("duplicate required authorization actions")
        return self


class CreateRegistryObjectRequest(FrozenContract):
    business_key: LogicalKey
    name: Name
    organization_id: UUID | None = None
    workspace_id: UUID | None = None
    owner_principal_id: UUID
    reason: Reason

    @model_validator(mode="after")
    def valid_scope(self) -> Self:
        for name in ("organization_id", "workspace_id", "owner_principal_id"):
            value = getattr(self, name)
            if value is not None:
                non_nil_uuid(value, name)
        if self.workspace_id is not None and self.organization_id is None:
            raise ValueError("workspace requires an organization")
        return self


class UpdateRegistryObjectRequest(FrozenContract):
    name: Name | None = None
    status: Literal["active", "disabled"] | None = None
    owner_principal_id: UUID | None = None
    reason: Reason

    @model_validator(mode="after")
    def nonempty_update(self) -> Self:
        if self.name is None and self.status is None and self.owner_principal_id is None:
            raise ValueError("at least one metadata field is required")
        if self.owner_principal_id is not None:
            non_nil_uuid(self.owner_principal_id, "owner_principal_id")
        return self


class RegistryOperationRequest(FrozenContract):
    reason: Reason


class CreateRegistryVersionRequest(FrozenContract):
    expected_current_version: Annotated[int, Field(strict=True, ge=0, le=2147483646)]
    name: Name
    binding_id: LogicalKey
    schemas: CapabilitySchemasContract
    governance: RegistryGovernance
    dependencies: tuple[DependencyContract, ...] = Field(default=(), max_length=64)
    reason: Reason


class StoredRegistryDefinition(FrozenContract):
    name: Name
    schema_version: Annotated[int, Field(strict=True, ge=1, le=1)]
    input_schema: dict[str, JsonValue]
    output_schema: dict[str, JsonValue]
    binding_id: LogicalKey
    implementation_digest: Checksum
    input_schema_checksum: Checksum
    output_schema_checksum: Checksum
    workflow_type: str | None
    workflow_build_id: str | None
    workflow_contract_version: PositiveInteger | None
    details: RegistryGovernance
    dependencies: tuple[DependencyContract, ...] = Field(max_length=64)


class RegistrySnapshot(FrozenContract):
    kind: RegistryKind
    scope: AssetScopeContract
    object_id: UUID
    version: PositiveInteger
    definition: StoredRegistryDefinition


class RegistryObjectView(ContractModel):
    kind: RegistryKind
    id: UUID
    tenant_id: UUID
    organization_id: UUID | None
    workspace_id: UUID | None
    owner_principal_id: UUID
    business_key: str
    name: str
    status: Literal["active", "disabled"]
    revision: PositiveInteger
    current_version: PositiveInteger | None


class RegistryObjectList(ContractModel):
    items: list[RegistryObjectView]
    total: Annotated[int, Field(strict=True, ge=0)]
    next_cursor: str | None


class RegistryVersionView(ContractModel):
    snapshot: RegistrySnapshot
    checksum: Checksum


class RegistryVersionList(ContractModel):
    items: list[RegistryVersionView]
    total: Annotated[int, Field(strict=True, ge=0)]


class RegistryBindingRequirement(FrozenContract):
    kind: RegistryKind
    binding_id: LogicalKey


class RegistryImplementationView(FrozenContract):
    kind: RegistryKind
    binding_id: LogicalKey
    name: Name
    summary: Annotated[str, Field(min_length=1, max_length=1000)]
    implementation_digest: Checksum
    schemas: CapabilitySchemasContract
    workflow_type: str | None
    workflow_build_id: str | None
    workflow_contract_version: PositiveInteger | None
    required_bindings: tuple[RegistryBindingRequirement, ...]
    availability: Literal["packaged_runtime_unverified"] = "packaged_runtime_unverified"


class RegistryImplementationList(ContractModel):
    scope: AssetScopeContract
    items: list[RegistryImplementationView]
    total: Annotated[int, Field(strict=True, ge=0)]
