"""Environment authoring exposes logical targets; protected frozen configuration stays internal."""

from __future__ import annotations

from typing import Annotated, Literal, Self
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import ConfigDict, Field, model_validator

from gridcrew_contracts.assembly import (
    AssetScopeContract,
    AssetVersionContract,
    Checksum,
    DependencyContract,
    FrozenContract,
    LogicalKey,
    PositiveInteger,
    non_nil_uuid,
)
from gridcrew_contracts.base import ContractModel
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.registry import CreateRegistryObjectRequest, Reason


class CreateConnectorEnvironmentRequest(FrozenContract):
    metadata: CreateRegistryObjectRequest
    connector: DependencyContract
    target_key: LogicalKey

    @model_validator(mode="after")
    def connector_kind(self) -> Self:
        if self.connector.reference.kind != "connector":
            raise ValueError("environment requires an exact connector version")
        return self


class ReviseConnectorEnvironmentRequest(FrozenContract):
    expected_current_version: Annotated[int, Field(strict=True, ge=1, le=2147483646)]
    connector: DependencyContract
    target_key: LogicalKey
    reason: Reason

    @model_validator(mode="after")
    def connector_kind(self) -> Self:
        if self.connector.reference.kind != "connector":
            raise ValueError("environment requires an exact connector version")
        return self


class ProtectedConnectorTarget(FrozenContract):
    model_config = ConfigDict(hide_input_in_errors=True)
    target_key: LogicalKey
    scope: AssetScopeContract
    protocol_profile: Literal["gridcrew.synthetic.documents.http.v1"]
    binding_id: Literal["gridcrew.m3.synthetic.documents.connector.v1"]
    endpoint_allowlist: tuple[str, ...] = Field(min_length=1, max_length=1, repr=False)
    credential_ref: Literal["env:GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN"] | None = Field(
        default=None, repr=False
    )
    request_timeout_seconds: Annotated[int, Field(strict=True, ge=1, le=60)]

    @model_validator(mode="after")
    def bounded_origin(self) -> Self:
        origin = self.endpoint_allowlist[0]
        parsed = urlsplit(origin)
        try:
            port = parsed.port
        except ValueError:
            raise ValueError("invalid protected target origin") from None
        if (
            parsed.scheme != "http"
            or parsed.hostname != "127.0.0.1"
            or port is None
            or not 1024 <= port <= 65535
            or origin != f"http://127.0.0.1:{port}"
        ):
            raise ValueError("invalid protected target profile")
        return self


class StoredConnectorEnvironmentDefinition(FrozenContract):
    kind: Literal["connector_environment"] = "connector_environment"
    schema_version: Annotated[int, Field(strict=True, ge=1, le=1)] = 1
    name: Annotated[str, Field(min_length=1, max_length=256)]
    connector: DependencyContract
    dependencies: tuple[DependencyContract, ...] = Field(min_length=1, max_length=1)
    target: ProtectedConnectorTarget = Field(repr=False)
    target_checksum: Checksum
    endpoint_allowlist_checksum: Checksum

    @model_validator(mode="after")
    def exact_dependency(self) -> Self:
        if self.connector.reference.kind != "connector" or self.dependencies != (self.connector,):
            raise ValueError("environment must declare exactly its actual connector dependency")
        if self.connector.binding_id != self.target.binding_id:
            raise ValueError("connector does not implement the target protocol profile")
        if self.name != self.name.strip() or not self.name:
            raise ValueError("environment name must be trimmed")
        return self


class StoredConnectorEnvironmentSnapshot(FrozenContract):
    model_config = ConfigDict(hide_input_in_errors=True)
    kind: Literal["connector_environment"] = "connector_environment"
    scope: AssetScopeContract
    object_id: UUID
    version: PositiveInteger
    definition: StoredConnectorEnvironmentDefinition = Field(repr=False)

    @model_validator(mode="after")
    def scoped_snapshot(self) -> Self:
        non_nil_uuid(self.object_id, "object_id")
        for scope in (self.definition.connector.reference.scope, self.definition.target.scope):
            if (
                scope.tenant_id != self.scope.tenant_id
                or scope.organization_id not in (None, self.scope.organization_id)
                or scope.workspace_id not in (None, self.scope.workspace_id)
            ):
                raise ValueError("environment dependency or target is outside its scope")
        assembly_bytes(self.model_dump(mode="json"))
        return self


class ConnectorEnvironmentView(ContractModel):
    id: UUID
    tenant_id: UUID
    organization_id: UUID | None
    workspace_id: UUID | None
    owner_principal_id: UUID
    business_key: str
    name: str
    status: Literal["active", "disabled"]
    revision: PositiveInteger
    current_version: PositiveInteger
    reference: AssetVersionContract
    connector: DependencyContract
    target_key: LogicalKey
    target_checksum: Checksum
    protocol_profile: Literal["gridcrew.synthetic.documents.http.v1"]
    credential_reference_configured: Annotated[bool, Field(strict=True)]


class ConnectorEnvironmentList(ContractModel):
    items: tuple[ConnectorEnvironmentView, ...]
    total: Annotated[int, Field(strict=True, ge=0)]
    next_cursor: str | None


class ConnectorTargetChoice(FrozenContract):
    target_key: LogicalKey
    scope: AssetScopeContract
    target_checksum: Checksum
    protocol_profile: Literal["gridcrew.synthetic.documents.http.v1"]
    binding_id: Literal["gridcrew.m3.synthetic.documents.connector.v1"]
    credential_reference_configured: Annotated[bool, Field(strict=True)]
    availability: Literal["configured_health_unverified"] = "configured_health_unverified"


class ConnectorTargetChoices(ContractModel):
    scope: AssetScopeContract
    items: tuple[ConnectorTargetChoice, ...]
    total: Annotated[int, Field(strict=True, ge=0)]
