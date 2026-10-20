"""Versioned draft and assembled-release bodies; lifecycle qualification is separate."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, JsonValue, model_validator

from gridcrew_contracts.assembly import (
    AssetScopeContract,
    AssetVersionContract,
    Checksum,
    DependencyContract,
    FrozenContract,
    PositiveInteger,
    non_nil_uuid,
)
from gridcrew_contracts.json_values import decode_json

BoundedText = Annotated[str, Field(min_length=1, max_length=1000)]


def assembly_bytes(value: object) -> bytes:
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    decoded = decode_json(encoded, max_bytes=262144, max_depth=24, max_nodes=16384)
    stack = [decoded]
    while stack:
        item = stack.pop()
        if isinstance(item, float):
            raise ValueError("assembly JSON requires integer numbers")
        if isinstance(item, dict):
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return encoded


def _identity(ref: AssetVersionContract) -> tuple[str, UUID, int]:
    return ref.kind, ref.object_id, ref.version


def _within(ref: AssetVersionContract, scope: AssetScopeContract) -> bool:
    return (
        ref.scope.tenant_id == scope.tenant_id
        and ref.scope.workspace_id is None
        and ref.scope.organization_id in (None, scope.organization_id)
    )


class AssemblyContent(FrozenContract):
    """Partial drafts retain missing references explicitly, not fabricated placeholder IDs."""

    schema_version: Literal[1] = 1
    position: AssetVersionContract
    responsibilities: tuple[BoundedText, ...] = Field(default=(), max_length=64)
    prohibited_goals: tuple[BoundedText, ...] = Field(default=(), max_length=64)
    escalation_rules: tuple[BoundedText, ...] = Field(default=(), max_length=32)
    workflow: DependencyContract | None = None
    skills: tuple[DependencyContract, ...] = Field(default=(), max_length=32)
    tools: tuple[DependencyContract, ...] = Field(default=(), max_length=32)
    connectors: tuple[DependencyContract, ...] = Field(default=(), max_length=16)
    environments: tuple[AssetVersionContract, ...] = Field(default=(), max_length=16)
    knowledge: tuple[AssetVersionContract, ...] = Field(default=(), max_length=32)
    model_policy: AssetVersionContract | None = None
    autonomy_policy: AssetVersionContract | None = None
    memory_policy: AssetVersionContract | None = None
    data_scope_policy: AssetVersionContract | None = None
    prompt: AssetVersionContract | None = None
    permission_policies: tuple[AssetVersionContract, ...] = Field(default=(), max_length=32)

    @model_validator(mode="after")
    def typed_references(self) -> Self:
        if self.position.kind != "position":
            raise ValueError("assembly requires a position version")
        if self.workflow is not None and self.workflow.reference.kind != "workflow":
            raise ValueError("workflow reference has the wrong kind")
        for field, kind in (("skills", "skill"), ("tools", "tool"), ("connectors", "connector")):
            if any(dep.reference.kind != kind for dep in getattr(self, field)):
                raise ValueError("capability reference has the wrong kind")
        for field, kind in (
            ("environments", "connector_environment"),
            ("knowledge", "knowledge_snapshot"),
            ("permission_policies", "permission_policy"),
        ):
            if any(ref.kind != kind for ref in getattr(self, field)):
                raise ValueError("configuration reference has the wrong kind")
        for field in (
            "model_policy",
            "autonomy_policy",
            "memory_policy",
            "data_scope_policy",
            "prompt",
        ):
            ref = getattr(self, field)
            if ref is not None and ref.kind != field:
                raise ValueError("policy reference has the wrong kind")
        if any(
            value != value.strip()
            for value in (*self.responsibilities, *self.prohibited_goals, *self.escalation_rules)
        ):
            raise ValueError("assembly boundaries must be trimmed")
        return self


class EmployeeIdentitySnapshot(FrozenContract):
    employee_id: UUID
    principal_id: UUID
    business_key: Annotated[str, Field(min_length=1, max_length=128)]
    display_name: Annotated[str, Field(min_length=1, max_length=256)]
    owner_principal_id: UUID

    @model_validator(mode="after")
    def valid_identity(self) -> Self:
        for name in ("employee_id", "principal_id", "owner_principal_id"):
            non_nil_uuid(getattr(self, name), name)
        if not self.business_key.strip() or not self.display_name.strip():
            raise ValueError("employee identity text must not be blank")
        return self


class AssemblyDraftSnapshot(FrozenContract):
    schema_version: Literal[1] = 1
    scope: AssetScopeContract
    draft_id: UUID
    employee: EmployeeIdentitySnapshot
    revision: PositiveInteger
    content: AssemblyContent

    @model_validator(mode="after")
    def same_scope(self) -> Self:
        non_nil_uuid(self.draft_id, "draft_id")
        if self.scope.organization_id is None or self.scope.workspace_id is not None:
            raise ValueError("employee drafts require an organization scope")
        if self.content.position.scope != self.scope:
            raise ValueError("position belongs to another scope")
        assembly_bytes(self.model_dump(mode="json"))
        return self


class ResolvedDependencyNode(FrozenContract):
    descriptor: DependencyContract
    dependencies: tuple[DependencyContract, ...] = Field(default=(), max_length=64)


class ReleaseDependencyManifest(FrozenContract):
    schema_version: Literal[2] = 2
    scope: AssetScopeContract
    nodes: tuple[ResolvedDependencyNode, ...] = Field(min_length=1, max_length=128)

    @model_validator(mode="after")
    def valid_graph(self) -> Self:
        descriptors = {_identity(node.descriptor.reference): node.descriptor for node in self.nodes}
        pins = {
            (ref.kind, ref.object_id) for ref in (node.descriptor.reference for node in self.nodes)
        }
        if len(descriptors) != len(self.nodes) or len(pins) != len(self.nodes):
            raise ValueError("closure contains duplicate or conflicting versions")
        edges = {}
        for node in self.nodes:
            if not _within(node.descriptor.reference, self.scope):
                raise ValueError("closure contains an out-of-scope reference")
            keys = tuple(_identity(dep.reference) for dep in node.dependencies)
            if len(set(keys)) != len(keys):
                raise ValueError("closure contains duplicate edges")
            if any(descriptors.get(_identity(dep.reference)) != dep for dep in node.dependencies):
                raise ValueError("closure edge points to a missing or different descriptor")
            edges[_identity(node.descriptor.reference)] = keys
        heights: dict[tuple[str, UUID, int], int] = {}
        active: set[tuple[str, UUID, int]] = set()

        def visit(key: tuple[str, UUID, int], depth: int) -> int:
            if key in active or depth > 24:
                raise ValueError("closure has a cycle or exceeds depth limit")
            if key in heights:
                return heights[key]
            active.add(key)
            height = 0
            for child in edges[key]:
                height = max(height, 1 + visit(child, depth + 1))
            active.remove(key)
            if height > 24:
                raise ValueError("closure exceeds depth limit")
            heights[key] = height
            return height

        for key in edges:
            visit(key, 0)
        assembly_bytes(self.model_dump(mode="json"))
        return self


class AssembledWorkflowSnapshot(FrozenContract):
    type: Annotated[str, Field(min_length=1, max_length=128)]
    build_id: Annotated[str, Field(min_length=1, max_length=256)]
    contract_version: PositiveInteger


class AssembledReleaseSnapshot(FrozenContract):
    schema_version: Literal[2] = 2
    source_kind: Literal["assembly"] = "assembly"
    scope: AssetScopeContract
    employee_id: UUID
    release_version: PositiveInteger
    draft_id: UUID
    draft_revision: PositiveInteger
    draft_checksum: Checksum
    employee: EmployeeIdentitySnapshot
    content: AssemblyContent
    workflow: AssembledWorkflowSnapshot
    input_schema: dict[str, JsonValue]
    output_schema: dict[str, JsonValue]
    policy_references: tuple[Annotated[str, Field(min_length=1, max_length=128)], ...] = Field(
        min_length=1, max_length=32
    )
    dependency_manifest: ReleaseDependencyManifest
    dependency_checksum: Checksum

    @model_validator(mode="after")
    def complete_content(self) -> Self:
        non_nil_uuid(self.employee_id, "employee_id")
        non_nil_uuid(self.draft_id, "draft_id")
        if self.employee.employee_id != self.employee_id:
            raise ValueError("release employee identity does not match")
        content = self.content
        if (
            not content.responsibilities
            or not content.prohibited_goals
            or not content.skills
            or content.workflow is None
        ):
            raise ValueError("candidate requires boundaries and real capabilities")
        if (
            any(
                getattr(content, field) is None
                for field in (
                    "model_policy",
                    "autonomy_policy",
                    "memory_policy",
                    "data_scope_policy",
                    "prompt",
                )
            )
            or not content.permission_policies
        ):
            raise ValueError("candidate requires all versioned policies")
        if self.scope != self.dependency_manifest.scope:
            raise ValueError("dependency closure scope differs from release")
        if self.scope.organization_id is None or self.scope.workspace_id is not None:
            raise ValueError("assembled releases require an organization scope")
        if content.position.scope != self.scope:
            raise ValueError("position scope differs from release")
        refs = [
            content.position,
            *content.environments,
            *content.knowledge,
            *content.permission_policies,
        ]
        for field in (
            "model_policy",
            "autonomy_policy",
            "memory_policy",
            "data_scope_policy",
            "prompt",
        ):
            ref = getattr(content, field)
            if ref is not None:
                refs.append(ref)
        deps = [*content.skills, *content.tools, *content.connectors]
        if content.workflow is not None:
            deps.append(content.workflow)
        nodes = {
            _identity(node.descriptor.reference): node for node in self.dependency_manifest.nodes
        }
        if any(
            nodes.get(_identity(ref)) is None or nodes[_identity(ref)].descriptor.reference != ref
            for ref in refs
        ) or any(
            nodes.get(_identity(dep.reference)) is None
            or nodes[_identity(dep.reference)].descriptor != dep
            for dep in deps
        ):
            raise ValueError("assembly roots are missing from the closure")
        reachable: set[tuple[str, UUID, int]] = set()
        pending = [_identity(ref) for ref in refs] + [_identity(dep.reference) for dep in deps]
        while pending:
            key = pending.pop()
            if key not in reachable:
                reachable.add(key)
                pending.extend(_identity(dep.reference) for dep in nodes[key].dependencies)
        if reachable != set(nodes):
            raise ValueError("closure contains dependencies unreachable from assembly roots")
        expected = sorted(f"{ref.object_id}:{ref.version}" for ref in content.permission_policies)
        if sorted(self.policy_references) != expected or len(set(expected)) != len(expected):
            raise ValueError("permission policy references differ from assembly")
        if (
            hashlib.sha256(
                assembly_bytes(self.dependency_manifest.model_dump(mode="json"))
            ).hexdigest()
            != self.dependency_checksum
        ):
            raise ValueError("dependency checksum mismatch")
        if content.workflow is not None:
            if (
                hashlib.sha256(assembly_bytes(self.input_schema)).hexdigest()
                != content.workflow.input_schema_checksum
                or hashlib.sha256(assembly_bytes(self.output_schema)).hexdigest()
                != content.workflow.output_schema_checksum
            ):
                raise ValueError("workflow schema checksum mismatch")
        assembly_bytes(self.model_dump(mode="json"))
        return self


class CreateAssemblyDraftRequest(FrozenContract):
    content: AssemblyContent | None = None
    reason: Annotated[str, Field(min_length=1, max_length=512)]


class UpdateAssemblyDraftRequest(FrozenContract):
    content: AssemblyContent
    reason: Annotated[str, Field(min_length=1, max_length=512)]


class CreateAssemblyCandidateRequest(FrozenContract):
    reason: Annotated[str, Field(min_length=1, max_length=512)]


class AssemblyDraftView(FrozenContract):
    snapshot: AssemblyDraftSnapshot
    checksum: Checksum
    current_revision: Annotated[int, Field(strict=True, ge=1, le=2147483647)]
    current_owner_principal_id: UUID


class AssemblyDraftList(FrozenContract):
    items: tuple[AssemblyDraftView, ...]
    total: Annotated[int, Field(strict=True, ge=0)]
    next_cursor: str | None


class AssemblyCandidateView(FrozenContract):
    release_id: UUID
    snapshot: AssembledReleaseSnapshot
    checksum: Checksum
    evaluation_context_id: UUID
    evaluation_principal_id: UUID
    evaluation_workspace_id: UUID
    evaluation_state: Literal["not_started"] = "not_started"
    publication_state: Literal["not_published"] = "not_published"

    @model_validator(mode="after")
    def isolated_identity(self) -> Self:
        for name in (
            "release_id",
            "evaluation_context_id",
            "evaluation_principal_id",
            "evaluation_workspace_id",
        ):
            non_nil_uuid(getattr(self, name), name)
        if self.evaluation_principal_id == self.snapshot.employee.principal_id:
            raise ValueError("candidate evaluation identity must be separate")
        if (
            hashlib.sha256(assembly_bytes(self.snapshot.model_dump(mode="json"))).hexdigest()
            != self.checksum
        ):
            raise ValueError("candidate checksum mismatch")
        return self


class AssemblyCandidateHistoryView(FrozenContract):
    receipt: AssemblyCandidateView
    status: Literal["executable", "revoked"]
    assembled_at: datetime
    assembled_by: UUID
    revoked_at: datetime | None
    publication_id: UUID | None
    published_at: datetime | None
    evaluation_gate_id: UUID | None
    evaluation_gate_decision: Literal["pending", "passed", "failed", "unknown"] | None
    evaluation_service: Literal["not_ready"] = "not_ready"

    @model_validator(mode="after")
    def real_facts(self) -> Self:
        non_nil_uuid(self.assembled_by, "assembled_by")
        if (self.status == "revoked") != (self.revoked_at is not None):
            raise ValueError("candidate revocation fact mismatch")
        if (self.publication_id is None) != (self.published_at is None):
            raise ValueError("candidate publication fact mismatch")
        if (self.evaluation_gate_id is None) != (self.evaluation_gate_decision is None):
            raise ValueError("candidate evaluation fact mismatch")
        return self


class AssemblyCandidateHistoryList(FrozenContract):
    items: tuple[AssemblyCandidateHistoryView, ...]
    total: Annotated[int, Field(strict=True, ge=0)]
    next_cursor: str | None
