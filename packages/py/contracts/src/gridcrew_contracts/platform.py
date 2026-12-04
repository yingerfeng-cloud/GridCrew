"""Tenant, organization, and workspace HTTP contracts."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import Field

from gridcrew_contracts.base import ContractModel

ResourceStatus = Literal["active", "disabled"]


class TenantView(ContractModel):
    id: UUID
    business_key: str
    name: str
    status: ResourceStatus
    version: int = Field(ge=1)


class UpdateTenantRequest(ContractModel):
    expected_version: int = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=256)
    status: ResourceStatus | None = None


class OrganizationView(ContractModel):
    id: UUID
    tenant_id: UUID
    business_key: str
    name: str
    parent_id: UUID | None
    status: ResourceStatus
    version: int = Field(ge=1)


class OrganizationList(ContractModel):
    items: list[OrganizationView]
    total: int = Field(ge=0)
    next_cursor: str | None


class CreateOrganizationRequest(ContractModel):
    business_key: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=256)
    parent_id: UUID | None = None


class UpdateOrganizationRequest(ContractModel):
    expected_version: int = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=256)
    status: ResourceStatus | None = None


class WorkspaceView(ContractModel):
    id: UUID
    tenant_id: UUID
    organization_id: UUID
    business_key: str
    name: str
    status: ResourceStatus
    version: int = Field(ge=1)


class WorkspaceList(ContractModel):
    items: list[WorkspaceView]
    total: int = Field(ge=0)
    next_cursor: str | None


class CreateWorkspaceRequest(ContractModel):
    organization_id: UUID
    business_key: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=256)


class UpdateWorkspaceRequest(ContractModel):
    expected_version: int = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=256)
    status: ResourceStatus | None = None
