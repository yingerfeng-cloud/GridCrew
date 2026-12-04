"""M1 Artifact, immutable version, Evidence, and link HTTP contracts."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field

from gridcrew_contracts.base import ContractModel


class CreateArtifactRequest(ContractModel):
    workspace_id: UUID
    business_key: str = Field(min_length=1, max_length=128)
    title: str = Field(min_length=1, max_length=512)


class ArtifactView(ContractModel):
    id: UUID
    tenant_id: UUID
    organization_id: UUID
    workspace_id: UUID
    business_key: str
    title: str
    status: str
    current_version: int | None
    version: int = Field(ge=1)


class ArtifactList(ContractModel):
    items: list[ArtifactView]
    total: int = Field(ge=0)
    next_cursor: str | None


class ArtifactVersionView(ContractModel):
    artifact_id: UUID
    version: int = Field(ge=1)
    checksum: str = Field(min_length=64, max_length=64)
    size_bytes: int = Field(gt=0)
    media_type: str
    storage_status: Literal["pending_storage", "available", "failed"]
    scan_status: Literal["not_scanned", "clean", "blocked", "failed"]
    created_by: UUID


class ArtifactVersionList(ContractModel):
    items: list[ArtifactVersionView]
    total: int = Field(ge=0)


class EvidenceView(ContractModel):
    id: UUID
    tenant_id: UUID
    organization_id: UUID | None
    workspace_id: UUID | None
    source_kind: str
    source: str
    request_id: str | None
    service_or_model_version: str | None
    data_time: datetime | None
    checksum: str = Field(min_length=64, max_length=64)
    verification_status: Literal["unverified", "verified", "failed"]
    verification_details: dict[str, object]
    schema_version: int = Field(ge=1)
    actor_id: UUID
    correlation_id: str
    trace_id: str
    created_at: datetime


class EvidenceList(ContractModel):
    items: list[EvidenceView]
    total: int = Field(ge=0)
    next_cursor: str | None


class CreateEvidenceRequest(ContractModel):
    workspace_id: UUID | None = None
    source_kind: str = Field(min_length=1, max_length=64)
    source: str = Field(min_length=1, max_length=1024)
    request_id: str | None = Field(default=None, min_length=1, max_length=256)
    service_or_model_version: str | None = Field(default=None, min_length=1, max_length=256)
    data_time: datetime | None = None
    checksum: str = Field(pattern=r"^[0-9a-fA-F]{64}$")


class ArtifactUploadView(ContractModel):
    upload_id: UUID
    operation_id: UUID
    state: Literal["pending_storage", "committed", "failed"]
    artifact: ArtifactView
    artifact_version: ArtifactVersionView
    evidence: EvidenceView


class CreateArtifactEvidenceLinkRequest(ContractModel):
    artifact_id: UUID
    artifact_version: int = Field(ge=1)
    evidence_id: UUID
    relation_type: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")


class RevokeArtifactEvidenceLinkRequest(ContractModel):
    status: Literal["revoked"]
    reason: str = Field(min_length=1, max_length=2000)


class ArtifactEvidenceLinkView(ContractModel):
    id: UUID
    tenant_id: UUID
    artifact_id: UUID
    artifact_version: int = Field(ge=1)
    evidence_id: UUID
    relation_type: str
    status: Literal["active", "revoked"]
    created_by: UUID
    revoked_by: UUID | None
    revoked_at: datetime | None
    created_at: datetime
