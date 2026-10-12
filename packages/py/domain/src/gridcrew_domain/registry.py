"""Immutable capability versions and deployment binding values, without I/O."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import cast

from gridcrew_domain.assembly import (
    REGISTRY_KINDS,
    AssetKind,
    AssetVersionReference,
    DependencyDescriptor,
    payload_checksum,
    require_checksum,
    require_key,
    require_positive,
)


def canonical_object(value: object, *, max_bytes: int = 131072) -> str:
    """Detach JSON and reject nonportable values before content addressing."""
    nodes = 0

    def inspect(item: object, depth: int) -> None:
        nonlocal nodes
        nodes += 1
        if depth > 24 or nodes > 8192:
            raise ValueError("registry JSON exceeds structural limits")
        if item is None or type(item) in {str, bool, int}:
            return
        if isinstance(item, dict):
            if any(not isinstance(key, str) for key in item):
                raise ValueError("registry JSON keys must be strings")
            for child in item.values():
                inspect(child, depth + 1)
            return
        if isinstance(item, list):
            for child in item:
                inspect(child, depth + 1)
            return
        raise ValueError("registry JSON accepts no floats or non-JSON values")

    if not isinstance(value, dict):
        raise ValueError("registry JSON must be an object")
    inspect(value, 0)
    result = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    if len(result.encode("utf-8")) > max_bytes:
        raise ValueError("registry JSON exceeds byte limit")
    return result


@dataclass(frozen=True, slots=True)
class DeploymentBinding:
    """Provided by the server deployment catalog; never by a model/API permission flag."""

    kind: AssetKind
    binding_id: str
    implementation_digest: str
    input_schema_checksum: str
    output_schema_checksum: str
    workflow_type: str | None = None
    workflow_build_id: str | None = None
    workflow_contract_version: int | None = None

    def __post_init__(self) -> None:
        if self.kind not in REGISTRY_KINDS:
            raise ValueError("deployment binding requires a registry kind")
        require_key(self.binding_id, "binding_id")
        for name in ("implementation_digest", "input_schema_checksum", "output_schema_checksum"):
            require_checksum(getattr(self, name), name)
        workflow_fields = (
            self.workflow_type,
            self.workflow_build_id,
            self.workflow_contract_version,
        )
        if self.kind is AssetKind.WORKFLOW:
            if not all(workflow_fields):
                raise ValueError("workflow binding requires type, build and contract")
            require_positive(cast(int, self.workflow_contract_version), "workflow contract")
        elif any(value is not None for value in workflow_fields):
            raise ValueError("only workflow bindings describe a Temporal build")


@dataclass(frozen=True, slots=True)
class RegistryDefinition:
    name: str
    input_schema_json: str
    output_schema_json: str
    binding: DeploymentBinding
    details_json: str
    dependencies: tuple[DependencyDescriptor, ...] = ()
    schema_version: int = 1

    def __post_init__(self) -> None:
        if not self.name or self.name != self.name.strip() or len(self.name) > 256:
            raise ValueError("registry name must be trimmed and bounded")
        require_positive(self.schema_version, "schema_version")
        if self.schema_version != 1:
            raise ValueError("unsupported registry schema version")
        for name in ("input", "output"):
            value = json.loads(getattr(self, f"{name}_schema_json"))
            normalized = canonical_object(value, max_bytes=32768)
            if value.get("type") != "object":
                raise ValueError("capability schema must describe an object")
            if payload_checksum(value) != getattr(self.binding, f"{name}_schema_checksum"):
                raise ValueError("schema does not match deployed binding")
            object.__setattr__(self, f"{name}_schema_json", normalized)
        details = json.loads(self.details_json)
        object.__setattr__(self, "details_json", canonical_object(details))
        deps = tuple(self.dependencies)
        if len(deps) > 64 or len({item.reference.identity for item in deps}) != len(deps):
            raise ValueError("duplicate or excessive registry dependencies")
        object.__setattr__(self, "dependencies", deps)

    def to_payload(self) -> dict[str, object]:
        binding = self.binding
        return {
            "name": self.name,
            "schema_version": self.schema_version,
            "input_schema": json.loads(self.input_schema_json),
            "output_schema": json.loads(self.output_schema_json),
            "binding_id": binding.binding_id,
            "implementation_digest": binding.implementation_digest,
            "input_schema_checksum": binding.input_schema_checksum,
            "output_schema_checksum": binding.output_schema_checksum,
            "workflow_type": binding.workflow_type,
            "workflow_build_id": binding.workflow_build_id,
            "workflow_contract_version": binding.workflow_contract_version,
            "details": json.loads(self.details_json),
            "dependencies": [
                dep.to_payload()
                for dep in sorted(self.dependencies, key=lambda d: d.reference.identity)
            ],
        }


@dataclass(frozen=True, slots=True)
class RegistryVersion:
    reference: AssetVersionReference
    definition: RegistryDefinition

    def __post_init__(self) -> None:
        if self.reference.kind is not self.definition.binding.kind:
            raise ValueError("version kind does not match deployed binding")
        if self.reference.schema_version != self.definition.schema_version:
            raise ValueError("version schema mismatch")
        canonical_object(self.snapshot_payload())
        if self.reference.checksum != payload_checksum(self.snapshot_payload()):
            raise ValueError("registry version checksum mismatch")
        if any(
            d.reference.scope.tenant_id != self.reference.scope.tenant_id
            for d in self.definition.dependencies
        ):
            raise ValueError("registry dependencies must belong to the same tenant")

    def snapshot_payload(self) -> dict[str, object]:
        return {
            "kind": self.reference.kind.value,
            "scope": self.reference.scope.to_payload(),
            "object_id": str(self.reference.object_id),
            "version": self.reference.version,
            "definition": self.definition.to_payload(),
        }

    def descriptor(self) -> DependencyDescriptor:
        binding = self.definition.binding
        return DependencyDescriptor(
            reference=self.reference,
            binding_id=binding.binding_id,
            implementation_digest=binding.implementation_digest,
            input_schema_checksum=binding.input_schema_checksum,
            output_schema_checksum=binding.output_schema_checksum,
        )
