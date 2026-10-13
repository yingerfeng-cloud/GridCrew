"""Server observations of diagnostic source reads; no content or evaluation verdict."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import AssetVersionContract, Checksum, FrozenContract, non_nil_uuid
from gridcrew_contracts.document_connector import DocumentReadInput, OperationKey


class SourceReadView(FrozenContract):
    id: UUID
    tenant_id: UUID
    actor_id: UUID
    purpose: Literal["registry_diagnostic"] = "registry_diagnostic"
    operation_key: OperationKey
    connector: AssetVersionContract
    environment: AssetVersionContract
    input: DocumentReadInput
    request_checksum: Checksum
    response_checksum: Checksum
    receipt_id: UUID
    service_version: Literal["gridcrew.synthetic-document-service.v1"]
    media_type: Literal["text/plain", "application/json"]
    size_bytes: Annotated[int, Field(strict=True, ge=1, le=65536)]
    data_time: AwareDatetime
    observed_at: AwareDatetime

    @model_validator(mode="after")
    def identity(self) -> Self:
        for value in (self.id, self.tenant_id, self.actor_id, self.receipt_id):
            non_nil_uuid(value, "source read identity")
        if (
            self.connector.kind != "connector"
            or self.environment.kind != "connector_environment"
            or self.connector.scope.tenant_id != self.tenant_id
            or self.environment.scope.tenant_id != self.tenant_id
        ):
            raise ValueError("source read references must belong to its tenant")
        return self


class SourceReadList(FrozenContract):
    items: tuple[SourceReadView, ...]
    # This bounded recent-history window is not an exhaustive listing.
    has_more: bool
