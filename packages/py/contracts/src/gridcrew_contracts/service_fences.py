"""Private single-use synthetic source admission boundary; never a Task lifecycle."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import (
    AssetScopeContract,
    AssetVersionContract,
    Checksum,
    FrozenContract,
    non_nil_uuid,
)
from gridcrew_contracts.document_connector import OperationKey
from gridcrew_contracts.service_journals import Sequence


class ServiceFenceInput(FrozenContract):
    profile: Literal["gridcrew.synthetic.service-admission.request.v1"] = (
        "gridcrew.synthetic.service-admission.request.v1"
    )
    request_key: OperationKey
    exclusive_owner: UUID
    expected_instance_id: UUID
    expected_scope: AssetScopeContract

    @model_validator(mode="after")
    def concrete_owner(self) -> Self:
        non_nil_uuid(self.exclusive_owner, "exclusive_owner")
        non_nil_uuid(self.expected_instance_id, "expected_instance_id")
        return self


class ServiceFenceRequest(FrozenContract):
    purpose: Literal["evaluation_exclusive_source_seal"] = "evaluation_exclusive_source_seal"
    connector: AssetVersionContract
    environment: AssetVersionContract
    input: ServiceFenceInput

    @model_validator(mode="after")
    def exact_environment(self) -> Self:
        if (self.connector.kind, self.environment.kind) != (
            "connector",
            "connector_environment",
        ) or self.connector.scope.tenant_id != self.environment.scope.tenant_id:
            raise ValueError("Source sealing requires its exact same-tenant connector/environment")
        return self


class ServiceAdmissionSeal(FrozenContract):
    profile: Literal["gridcrew.synthetic.service-admission.seal.v1"] = (
        "gridcrew.synthetic.service-admission.seal.v1"
    )
    service_version: Literal["gridcrew.synthetic-document-service.v1"]
    instance_id: UUID
    scope: AssetScopeContract
    request: ServiceFenceInput
    mode: Literal["exclusive_instance_no_reopen"] = "exclusive_instance_no_reopen"
    registered_at: AwareDatetime
    sealed_at: AwareDatetime
    document_end_sequence: Sequence
    publication_end_sequence: Sequence
    business_checksum: Checksum
    business_rows: tuple[Annotated[int, Field(strict=True, ge=0, le=8192)], ...] = Field(
        min_length=5, max_length=5
    )

    @model_validator(mode="after")
    def original_boundary(self) -> Self:
        if (
            self.instance_id != self.request.expected_instance_id
            or self.scope != self.request.expected_scope
            or self.sealed_at < self.registered_at
        ):
            raise ValueError("Seal must preserve its original instance and immutable registration")
        return self
