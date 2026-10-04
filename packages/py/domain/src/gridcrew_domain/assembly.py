"""Pure M3 assembly values; references do not grant runtime or publication rights."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, replace
from enum import StrEnum
from uuid import UUID

from gridcrew_domain.entities import ConcurrentModification


class AssetKind(StrEnum):
    SKILL = "skill"
    WORKFLOW = "workflow"
    TOOL = "tool"
    CONNECTOR = "connector"
    CONNECTOR_ENVIRONMENT = "connector_environment"
    POSITION_TEMPLATE = "position_template"
    POSITION = "position"
    EMPLOYEE_RELEASE = "employee_release"
    PROMPT = "prompt"
    MODEL_POLICY = "model_policy"
    AUTONOMY_POLICY = "autonomy_policy"
    PERMISSION_POLICY = "permission_policy"
    DATA_SCOPE_POLICY = "data_scope_policy"
    MEMORY_POLICY = "memory_policy"
    KNOWLEDGE_SNAPSHOT = "knowledge_snapshot"


REGISTRY_KINDS = frozenset(
    {AssetKind.SKILL, AssetKind.WORKFLOW, AssetKind.TOOL, AssetKind.CONNECTOR}
)


def require_uuid(value: UUID, name: str) -> None:
    if not isinstance(value, UUID) or value.int == 0:
        raise ValueError(f"{name} must be a non-nil UUID")


def require_positive(value: int, name: str) -> None:
    if type(value) is not int or value < 1:
        raise ValueError(f"{name} must be a positive integer")


def require_checksum(value: str, name: str = "checksum") -> None:
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise ValueError(f"{name} must be a lowercase SHA-256")


def require_key(value: str, name: str) -> None:
    if not isinstance(value, str) or re.fullmatch(r"[a-z][a-z0-9_.-]{0,127}", value) is None:
        raise ValueError(f"{name} must be a bounded logical key")


def payload_checksum(payload: object) -> str:
    encoded = json.dumps(
        payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True, slots=True)
class AssetScope:
    tenant_id: UUID
    organization_id: UUID | None = None
    workspace_id: UUID | None = None

    def __post_init__(self) -> None:
        require_uuid(self.tenant_id, "tenant_id")
        for name in ("organization_id", "workspace_id"):
            value = getattr(self, name)
            if value is not None:
                require_uuid(value, name)
        if self.workspace_id is not None and self.organization_id is None:
            raise ValueError("workspace scope requires an organization reference")

    def to_payload(self) -> dict[str, object]:
        return {
            "tenant_id": str(self.tenant_id),
            "organization_id": str(self.organization_id) if self.organization_id else None,
            "workspace_id": str(self.workspace_id) if self.workspace_id else None,
        }


@dataclass(frozen=True, slots=True)
class AssetVersionReference:
    kind: AssetKind
    scope: AssetScope
    object_id: UUID
    version: int
    checksum: str
    schema_version: int = 1

    def __post_init__(self) -> None:
        if not isinstance(self.kind, AssetKind) or not isinstance(self.scope, AssetScope):
            raise ValueError("asset kind and scope must be typed domain values")
        require_uuid(self.object_id, "object_id")
        require_positive(self.version, "version")
        require_positive(self.schema_version, "schema_version")
        require_checksum(self.checksum)

    @property
    def identity(self) -> tuple[AssetKind, UUID, UUID, int]:
        return self.kind, self.scope.tenant_id, self.object_id, self.version

    def to_payload(self) -> dict[str, object]:
        return {
            "kind": self.kind.value,
            "scope": self.scope.to_payload(),
            "object_id": str(self.object_id),
            "version": self.version,
            "checksum": self.checksum,
            "schema_version": self.schema_version,
        }


@dataclass(frozen=True, slots=True)
class DependencyDescriptor:
    """Describes a pinned dependency; resolution to deployed assets is a later port."""

    reference: AssetVersionReference
    binding_id: str | None = None
    implementation_digest: str | None = None
    input_schema_checksum: str | None = None
    output_schema_checksum: str | None = None

    def __post_init__(self) -> None:
        if self.reference.kind in REGISTRY_KINDS:
            if self.binding_id is None or self.implementation_digest is None:
                raise ValueError("registry dependency requires a binding and implementation digest")
        elif self.binding_id is not None or self.implementation_digest is not None:
            raise ValueError("only registry dependencies describe an implementation binding")
        if self.binding_id is not None:
            require_key(self.binding_id, "binding_id")
        for name in ("implementation_digest", "input_schema_checksum", "output_schema_checksum"):
            value = getattr(self, name)
            if value is not None:
                require_checksum(value, name)
        if (self.input_schema_checksum is None) != (self.output_schema_checksum is None):
            raise ValueError("input and output schema checksums must be supplied together")

    def to_payload(self) -> dict[str, object]:
        return {
            "reference": self.reference.to_payload(),
            "binding_id": self.binding_id,
            "implementation_digest": self.implementation_digest,
            "input_schema_checksum": self.input_schema_checksum,
            "output_schema_checksum": self.output_schema_checksum,
        }


@dataclass(frozen=True, slots=True)
class AssemblyDraftRevision:
    """Immutable draft content with optimistic revision checks, no persistence or activation."""

    scope: AssetScope
    draft_id: UUID
    employee_id: UUID
    editor_principal_id: UUID
    revision: int
    position: AssetVersionReference
    responsibilities: tuple[str, ...] = ()
    dependencies: tuple[DependencyDescriptor, ...] = ()
    schema_version: int = 1

    def __post_init__(self) -> None:
        for name in ("draft_id", "employee_id", "editor_principal_id"):
            require_uuid(getattr(self, name), name)
        require_positive(self.revision, "revision")
        require_positive(self.schema_version, "schema_version")
        if self.position.kind is not AssetKind.POSITION:
            raise ValueError("draft must reference a position, not a permission role")
        if self.position.scope.tenant_id != self.scope.tenant_id:
            raise ValueError("position reference must describe the draft tenant")
        if len(self.responsibilities) > 64 or any(
            not isinstance(value, str) or not value or value != value.strip() or len(value) > 1000
            for value in self.responsibilities
        ):
            raise ValueError("responsibilities must be bounded, nonblank, trimmed values")
        if len(self.dependencies) > 64:
            raise ValueError("draft supports at most 64 dependencies")
        identities = [item.reference.identity for item in self.dependencies]
        if len(set(identities)) != len(identities):
            raise ValueError("draft contains duplicate dependency versions")
        if any(
            item.reference.scope.tenant_id != self.scope.tenant_id for item in self.dependencies
        ):
            raise ValueError("dependency reference must describe the draft tenant")
        # Detach from caller-owned lists even if a caller ignores the tuple type hints.
        object.__setattr__(self, "responsibilities", tuple(self.responsibilities))
        object.__setattr__(self, "dependencies", tuple(self.dependencies))

    def to_payload(self) -> dict[str, object]:
        return {
            "scope": self.scope.to_payload(),
            "draft_id": str(self.draft_id),
            "employee_id": str(self.employee_id),
            "editor_principal_id": str(self.editor_principal_id),
            "revision": self.revision,
            "position": self.position.to_payload(),
            "responsibilities": list(self.responsibilities),
            "dependencies": [
                item.to_payload()
                for item in sorted(self.dependencies, key=lambda item: item.reference.identity)
            ],
            "schema_version": self.schema_version,
        }

    @property
    def content_checksum(self) -> str:
        return payload_checksum(self.to_payload())

    def revise(
        self,
        *,
        expected_revision: int,
        editor_principal_id: UUID,
        responsibilities: tuple[str, ...],
        dependencies: tuple[DependencyDescriptor, ...],
    ) -> AssemblyDraftRevision:
        require_positive(expected_revision, "expected_revision")
        if expected_revision != self.revision:
            raise ConcurrentModification("draft revision does not match")
        return replace(
            self,
            editor_principal_id=editor_principal_id,
            revision=self.revision + 1,
            responsibilities=responsibilities,
            dependencies=dependencies,
        )
