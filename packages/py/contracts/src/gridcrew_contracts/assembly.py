"""M3 software boundary schemas, deliberately not registered as HTTP endpoints."""

from __future__ import annotations

import hashlib
import json
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import ConfigDict, Field, model_validator

from gridcrew_contracts.base import ContractModel
from gridcrew_contracts.json_values import decode_json

Checksum = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
LogicalKey = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_.-]{0,127}$")]
PositiveInteger = Annotated[int, Field(strict=True, ge=1)]
AssetKindValue = Literal[
    "skill",
    "workflow",
    "tool",
    "connector",
    "connector_environment",
    "position_template",
    "position",
    "employee_release",
    "prompt",
    "model_policy",
    "autonomy_policy",
    "permission_policy",
    "data_scope_policy",
    "memory_policy",
    "knowledge_snapshot",
]


def non_nil_uuid(value: UUID, name: str) -> None:
    if value.int == 0:
        raise ValueError(f"{name} must be a non-nil UUID")


class FrozenContract(ContractModel):
    model_config = ConfigDict(extra="forbid", frozen=True, validate_default=True)


class AssetScopeContract(FrozenContract):
    tenant_id: UUID
    organization_id: UUID | None = None
    workspace_id: UUID | None = None

    @model_validator(mode="after")
    def validate_scope_shape(self) -> Self:
        non_nil_uuid(self.tenant_id, "tenant_id")
        for name in ("organization_id", "workspace_id"):
            value = getattr(self, name)
            if value is not None:
                non_nil_uuid(value, name)
        if self.workspace_id is not None and self.organization_id is None:
            raise ValueError("workspace scope requires an organization reference")
        return self


class AssetVersionContract(FrozenContract):
    kind: AssetKindValue
    scope: AssetScopeContract
    object_id: UUID
    version: PositiveInteger
    checksum: Checksum
    schema_version: PositiveInteger = 1

    @model_validator(mode="after")
    def validate_reference_shape(self) -> Self:
        non_nil_uuid(self.object_id, "object_id")
        return self


class DependencyContract(FrozenContract):
    reference: AssetVersionContract
    binding_id: LogicalKey | None = None
    implementation_digest: Checksum | None = None
    input_schema_checksum: Checksum | None = None
    output_schema_checksum: Checksum | None = None

    @model_validator(mode="after")
    def validate_binding_shape(self) -> Self:
        registry = self.reference.kind in {"skill", "workflow", "tool", "connector"}
        if registry and (self.binding_id is None or self.implementation_digest is None):
            raise ValueError("registry dependency requires a binding and implementation digest")
        if not registry and (self.binding_id is not None or self.implementation_digest is not None):
            raise ValueError("only registry dependencies describe an implementation binding")
        if (self.input_schema_checksum is None) != (self.output_schema_checksum is None):
            raise ValueError("input and output schema checksums must be supplied together")
        return self


class AssemblyDraftContract(FrozenContract):
    scope: AssetScopeContract
    draft_id: UUID
    employee_id: UUID
    editor_principal_id: UUID
    revision: PositiveInteger
    position: AssetVersionContract
    responsibilities: tuple[Annotated[str, Field(min_length=1, max_length=1000)], ...] = Field(
        default=(), max_length=64
    )
    dependencies: tuple[DependencyContract, ...] = Field(default=(), max_length=64)
    schema_version: PositiveInteger = 1

    @model_validator(mode="after")
    def validate_draft_shape(self) -> Self:
        for name in ("draft_id", "employee_id", "editor_principal_id"):
            non_nil_uuid(getattr(self, name), name)
        if self.position.kind != "position":
            raise ValueError("draft must reference a position")
        if self.position.scope.tenant_id != self.scope.tenant_id or any(
            item.reference.scope.tenant_id != self.scope.tenant_id for item in self.dependencies
        ):
            raise ValueError("draft references must describe its tenant")
        if any(value != value.strip() for value in self.responsibilities):
            raise ValueError("responsibilities must be trimmed values")
        identities = [
            (item.reference.kind, item.reference.object_id, item.reference.version)
            for item in self.dependencies
        ]
        if len(set(identities)) != len(identities):
            raise ValueError("draft contains duplicate dependency versions")
        return self


class PayloadReference(FrozenContract):
    """Reference only; existence and access must later be resolved by trusted adapters."""

    artifact_id: UUID
    artifact_version: PositiveInteger
    checksum: Checksum

    @model_validator(mode="after")
    def validate_reference(self) -> Self:
        non_nil_uuid(self.artifact_id, "artifact_id")
        return self


class OutputContractReference(FrozenContract):
    schema_key: LogicalKey
    schema_version: PositiveInteger
    checksum: Checksum


class CapabilitySchemasContract(FrozenContract):
    """Detached JSON Schema descriptions; no claim that arbitrary schemas can be executed."""

    schema_version: PositiveInteger = 1
    input_schema_json: Annotated[str, Field(min_length=2, max_length=32768)]
    output_schema_json: Annotated[str, Field(min_length=2, max_length=32768)]
    input_schema_checksum: Checksum
    output_schema_checksum: Checksum

    @model_validator(mode="after")
    def validate_schema_descriptions(self) -> Self:
        for name in ("input", "output"):
            schema = decode_json(getattr(self, f"{name}_schema_json"), max_bytes=32768)
            if not isinstance(schema, dict) or schema.get("type") != "object":
                raise ValueError("capability schema must describe a JSON object")
            encoded = json.dumps(
                schema, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
            ).encode("utf-8")
            if hashlib.sha256(encoded).hexdigest() != getattr(self, f"{name}_schema_checksum"):
                raise ValueError("capability schema description checksum mismatch")
        return self
