"""Isolated publication protocol facts; no caller assertion grants permission."""

import hashlib
from datetime import timedelta
from typing import Annotated, Any, Literal, Self
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import AwareDatetime, Field, TypeAdapter, model_validator

from gridcrew_contracts.assembly import (
    AssetScopeContract,
    AssetVersionContract,
    Checksum,
    FrozenContract,
    LogicalKey,
    PayloadReference,
    non_nil_uuid,
)
from gridcrew_contracts.employee_assembly import assembly_bytes

PUBLICATION_TOOL_BINDING = "gridcrew.m3.document.publish.tool.v1"
PUBLICATION_CONNECTOR_BINDING = "gridcrew.m3.synthetic.document-publish.connector.v1"
PUBLICATION_PROFILE: Literal["gridcrew.synthetic.document-publication.http.v1"] = (
    "gridcrew.synthetic.document-publication.http.v1"
)
SERVICE_VERSION: Literal["gridcrew.synthetic-document-service.v1"] = (
    "gridcrew.synthetic-document-service.v1"
)
PublicationVersion = Annotated[int, Field(strict=True, ge=0, le=2147483646)]


def publication_operation_id(
    tenant_id: UUID,
    task_id: UUID,
    release: AssetVersionContract,
    input_revision: int,
    step_key: str,
) -> UUID:
    return uuid5(
        NAMESPACE_URL,
        f"gridcrew.task.document.publication.v1:{tenant_id}:{task_id}:"
        f"{release.object_id}:{release.checksum}:{input_revision}:{step_key}",
    )


class DocumentPublicationInput(FrozenContract):
    source: PayloadReference
    publication_key: LogicalKey
    expected_version: PublicationVersion


class DocumentPublicationIntent(FrozenContract):
    profile: Literal["gridcrew.synthetic.document-publication.http.v1"] = PUBLICATION_PROFILE
    scope: AssetScopeContract
    task_id: UUID
    release: AssetVersionContract
    input_revision: Annotated[int, Field(strict=True, ge=1, le=7)]
    input_digest: Checksum
    step_key: LogicalKey
    tool: AssetVersionContract
    connector: AssetVersionContract
    environment: AssetVersionContract
    target_key: LogicalKey
    target_checksum: Checksum
    parameters: DocumentPublicationInput
    media_type: Literal["text/plain", "application/json"]
    size_bytes: Annotated[int, Field(strict=True, ge=1, le=65536)]
    expires_at: AwareDatetime

    @property
    def operation_id(self) -> UUID:
        # Run/attempt/parameters/approval are deliberately outside the operation identity.
        # Different content at the same Task logical operation is a conflict, not a new write.
        return publication_operation_id(
            self.scope.tenant_id, self.task_id, self.release, self.input_revision, self.step_key
        )

    @property
    def checksum(self) -> str:
        return publication_checksum(self)

    @model_validator(mode="after")
    def scoped_versions(self) -> Self:
        non_nil_uuid(self.task_id, "task_id")
        refs = (self.release, self.tool, self.connector, self.environment)
        if (
            self.scope.organization_id is None
            or self.scope.workspace_id is None
            or tuple(r.kind for r in refs)
            != ("employee_release", "tool", "connector", "connector_environment")
            or any(
                r.scope.tenant_id != self.scope.tenant_id
                or r.scope.organization_id not in (None, self.scope.organization_id)
                or r.scope.workspace_id not in (None, self.scope.workspace_id)
                for r in refs
            )
            or len(assembly_bytes(self.model_dump(mode="json"))) > 8192
        ):
            raise ValueError("Publication requires exact scoped versions and bounded source facts")
        return self


class DocumentPublicationPreview(FrozenContract):
    profile: Literal["gridcrew.synthetic.document-publication.http.v1"] = PUBLICATION_PROFILE
    service_version: Literal["gridcrew.synthetic-document-service.v1"] = SERVICE_VERSION
    operation_id: UUID
    intent_checksum: Checksum
    receipt_id: UUID
    effect: Literal["read"] = "read"
    publication_key: LogicalKey
    current_version: PublicationVersion
    current_checksum: Checksum | None
    next_version: Annotated[int, Field(strict=True, ge=1, le=2147483647)]
    source_checksum: Checksum
    size_bytes: Annotated[int, Field(strict=True, ge=1, le=65536)]
    observed_at: AwareDatetime
    expires_at: AwareDatetime

    @model_validator(mode="after")
    def exact_read_only_preview(self) -> Self:
        for name in ("operation_id", "receipt_id"):
            non_nil_uuid(getattr(self, name), name)
        if (
            (self.current_version == 0) != (self.current_checksum is None)
            or self.next_version != self.current_version + 1
            or not timedelta(0) < self.expires_at - self.observed_at <= timedelta(days=1)
        ):
            raise ValueError("Preview requires an actual target version and bounded expiry")
        return self


class DocumentPublicationWrite(FrozenContract):
    intent: DocumentPublicationIntent
    preview_receipt_id: UUID
    preview_checksum: Checksum
    approval_id: UUID
    approval_subject_digest: Checksum
    content_base64: Annotated[str, Field(min_length=4, max_length=87384, repr=False)]

    @model_validator(mode="after")
    def referenced_facts(self) -> Self:
        non_nil_uuid(self.preview_receipt_id, "preview_receipt_id")
        non_nil_uuid(self.approval_id, "approval_id")
        return self


class DocumentPublicationReceipt(FrozenContract):
    profile: Literal["gridcrew.synthetic.document-publication.http.v1"] = PUBLICATION_PROFILE
    service_version: Literal["gridcrew.synthetic-document-service.v1"] = SERVICE_VERSION
    operation_id: UUID
    intent_checksum: Checksum
    write_checksum: Checksum
    preview_receipt_id: UUID
    preview_checksum: Checksum
    approval_id: UUID
    approval_subject_digest: Checksum
    receipt_id: UUID
    effect: Literal["write"] = "write"
    publication_key: LogicalKey
    version: Annotated[int, Field(strict=True, ge=1, le=2147483647)]
    checksum: Checksum
    media_type: Literal["text/plain", "application/json"]
    size_bytes: Annotated[int, Field(strict=True, ge=1, le=65536)]
    committed_at: AwareDatetime

    @model_validator(mode="after")
    def real_receipt_ids(self) -> Self:
        for name in ("operation_id", "preview_receipt_id", "approval_id", "receipt_id"):
            non_nil_uuid(getattr(self, name), name)
        return self


class DocumentPublicationLookup(FrozenContract):
    operation_id: UUID
    intent_checksum: Checksum

    @model_validator(mode="after")
    def exact_operation(self) -> Self:
        non_nil_uuid(self.operation_id, "operation_id")
        return self


class DocumentPublicationMissing(DocumentPublicationLookup):
    profile: Literal["gridcrew.synthetic.document-publication.http.v1"] = PUBLICATION_PROFILE
    service_version: Literal["gridcrew.synthetic-document-service.v1"] = SERVICE_VERSION
    state: Literal["absent"] = "absent"


def publication_checksum(value: FrozenContract) -> str:
    return hashlib.sha256(assembly_bytes(value.model_dump(mode="json"))).hexdigest()


def publication_protocol_schemas() -> tuple[dict[str, Any], dict[str, Any]]:
    """All wire variants are JSON objects; preserve union validation at the root."""
    inputs: TypeAdapter[
        DocumentPublicationIntent | DocumentPublicationWrite | DocumentPublicationLookup
    ] = TypeAdapter(
        DocumentPublicationIntent | DocumentPublicationWrite | DocumentPublicationLookup
    )
    outputs: TypeAdapter[
        DocumentPublicationPreview | DocumentPublicationReceipt | DocumentPublicationMissing
    ] = TypeAdapter(
        DocumentPublicationPreview | DocumentPublicationReceipt | DocumentPublicationMissing
    )
    return ({"type": "object", **inputs.json_schema()}, {"type": "object", **outputs.json_schema()})
