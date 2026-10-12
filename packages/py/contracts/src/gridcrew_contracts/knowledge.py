"""Immutable knowledge references to actual, independently authorized source facts."""

from __future__ import annotations

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import (
    AssetScopeContract,
    Checksum,
    FrozenContract,
    LogicalKey,
    PositiveInteger,
    non_nil_uuid,
)
from gridcrew_contracts.base import ContractModel
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.registry import CreateRegistryObjectRequest

ReadPurpose = Literal["task_context", "evaluation_context", "assembly_reference"]


class KnowledgeSourceReference(FrozenContract):
    item_key: LogicalKey
    kind: Literal["artifact", "evidence"]
    artifact_id: UUID | None = None
    artifact_version: PositiveInteger | None = None
    evidence_id: UUID | None = None
    checksum: Checksum
    read_purpose: ReadPurpose = "assembly_reference"

    @model_validator(mode="after")
    def exact_source(self) -> Self:
        for name in ("artifact_id", "evidence_id"):
            value = getattr(self, name)
            if value is not None:
                non_nil_uuid(value, name)
        if self.kind == "artifact":
            if (
                self.artifact_id is None
                or self.artifact_version is None
                or self.evidence_id is not None
            ):
                raise ValueError("artifact source requires only its exact artifact version")
        elif (
            self.evidence_id is None
            or self.artifact_id is not None
            or self.artifact_version is not None
        ):
            raise ValueError("evidence source requires only its exact evidence identity")
        return self


class StoredKnowledgeItem(KnowledgeSourceReference):
    # Taken from the source fact, never supplied as an API trust assertion.
    data_time: AwareDatetime


class CreateKnowledgeSnapshotRequest(FrozenContract):
    metadata: CreateRegistryObjectRequest
    sources: tuple[KnowledgeSourceReference, ...] = Field(min_length=1, max_length=32)

    @model_validator(mode="after")
    def unique_sources(self) -> Self:
        _unique(self.sources)
        return self


def _unique(sources: tuple[KnowledgeSourceReference, ...]) -> None:
    if len({source.item_key for source in sources}) != len(sources):
        raise ValueError("duplicate knowledge item key")
    identities = [
        (source.kind, source.artifact_id, source.artifact_version, source.evidence_id)
        for source in sources
    ]
    if len(set(identities)) != len(identities):
        raise ValueError("duplicate knowledge source")


class KnowledgeDefinition(FrozenContract):
    kind: Literal["knowledge_snapshot"] = "knowledge_snapshot"
    schema_version: Annotated[int, Field(strict=True, ge=1, le=1)] = 1
    name: Annotated[str, Field(min_length=1, max_length=256)]
    items: tuple[StoredKnowledgeItem, ...] = Field(min_length=1, max_length=32)

    @model_validator(mode="after")
    def valid_items(self) -> Self:
        if self.name != self.name.strip() or not self.name:
            raise ValueError("knowledge name must be trimmed")
        _unique(self.items)
        if tuple(item.item_key for item in self.items) != tuple(
            sorted(item.item_key for item in self.items)
        ):
            raise ValueError("stored knowledge items must be ordered by key")
        return self


class StoredKnowledgeSnapshot(FrozenContract):
    kind: Literal["knowledge_snapshot"] = "knowledge_snapshot"
    scope: AssetScopeContract
    object_id: UUID
    version: PositiveInteger
    definition: KnowledgeDefinition

    @model_validator(mode="after")
    def valid_snapshot(self) -> Self:
        non_nil_uuid(self.object_id, "object_id")
        assembly_bytes(self.model_dump(mode="json"))
        return self


class KnowledgeSnapshotView(ContractModel):
    id: UUID
    tenant_id: UUID
    organization_id: UUID | None
    workspace_id: UUID | None
    owner_principal_id: UUID
    business_key: str
    name: str
    status: Literal["active", "disabled"]
    revision: PositiveInteger
    snapshot: StoredKnowledgeSnapshot
    checksum: Checksum


class KnowledgeSnapshotList(ContractModel):
    items: tuple[KnowledgeSnapshotView, ...]
    total: Annotated[int, Field(strict=True, ge=0)]
    next_cursor: str | None
