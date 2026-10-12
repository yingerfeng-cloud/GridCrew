"""Bounded platform-document connector contracts, without endpoint/permission assertions."""

from __future__ import annotations

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import (
    AssetVersionContract,
    Checksum,
    FrozenContract,
    LogicalKey,
    non_nil_uuid,
)

OperationKey = Annotated[str, Field(min_length=1, max_length=256, pattern=r"^[a-zA-Z0-9_.:-]+$")]
DocumentVersion = Annotated[int, Field(strict=True, ge=1, le=2147483647)]


class DocumentReadInput(FrozenContract):
    document_key: LogicalKey
    document_version: DocumentVersion
    expected_checksum: Checksum


class DocumentReadOutput(FrozenContract):
    request_key: OperationKey
    receipt_id: UUID
    service_version: Literal["gridcrew.synthetic-document-service.v1"]
    document_key: LogicalKey
    document_version: DocumentVersion
    checksum: Checksum
    media_type: Literal["text/plain", "application/json"]
    size_bytes: Annotated[int, Field(strict=True, ge=1, le=65536)]
    content_base64: Annotated[str, Field(min_length=4, max_length=87384)]
    data_time: AwareDatetime

    @model_validator(mode="after")
    def real_receipt_shape(self) -> Self:
        non_nil_uuid(self.receipt_id, "receipt_id")
        return self


class ConnectorDiagnosticReadRequest(FrozenContract):
    purpose: Literal["registry_diagnostic"] = "registry_diagnostic"
    operation_key: OperationKey
    connector: AssetVersionContract
    environment: AssetVersionContract
    input: DocumentReadInput

    @model_validator(mode="after")
    def exact_references(self) -> Self:
        if self.connector.kind != "connector" or self.environment.kind != "connector_environment":
            raise ValueError("diagnostic requires exact connector and environment versions")
        if self.connector.scope.tenant_id != self.environment.scope.tenant_id:
            raise ValueError("diagnostic references must belong to one tenant")
        return self
