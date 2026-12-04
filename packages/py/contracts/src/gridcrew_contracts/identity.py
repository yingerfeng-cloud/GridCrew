"""Authentication and current-principal HTTP contracts."""

from __future__ import annotations

from uuid import UUID

from pydantic import Field

from gridcrew_contracts.base import ContractModel
from gridcrew_contracts.platform import ResourceStatus


class TenantAccess(ContractModel):
    tenant_id: UUID
    business_key: str
    name: str


class CurrentPrincipal(ContractModel):
    principal_id: UUID
    actor_type: str
    display_name: str
    selected_tenant_id: UUID | None
    tenants: list[TenantAccess]
    csrf_token: str


class CurrentAuthorizationScope(ContractModel):
    tenant_id: UUID
    action_candidates: list[str]
    organization_ids: list[UUID]
    workspace_ids: list[UUID]
    policy_versions: list[str]


class TenantList(ContractModel):
    tenants: list[TenantAccess]


class SelectTenantRequest(ContractModel):
    tenant_id: UUID


class LogoutResult(ContractModel):
    revoked: bool = True
    idp_logout_url: str | None = None


class PrincipalView(ContractModel):
    id: UUID
    actor_type: str
    display_name: str
    status: ResourceStatus
    version: int = Field(ge=1)
    membership_status: ResourceStatus
    membership_version: int = Field(ge=1)


class PrincipalList(ContractModel):
    items: list[PrincipalView]
    total: int = Field(ge=0)
    next_cursor: str | None


class UpdatePrincipalMembershipRequest(ContractModel):
    expected_version: int = Field(ge=1)
    status: ResourceStatus


class ScopedMembershipView(ContractModel):
    id: UUID
    tenant_id: UUID
    scope_id: UUID
    principal_id: UUID
    status: ResourceStatus
    version: int = Field(ge=1)


class ScopedMembershipList(ContractModel):
    items: list[ScopedMembershipView]
    total: int = Field(ge=0)
    next_cursor: str | None


class CreateMembershipRequest(ContractModel):
    principal_id: UUID


class UpdateMembershipRequest(ContractModel):
    expected_version: int = Field(ge=1)
    status: ResourceStatus


class ServiceIdentityView(ContractModel):
    id: UUID
    tenant_id: UUID
    principal_id: UUID
    business_key: str
    display_name: str
    purpose: str
    status: ResourceStatus
    version: int = Field(ge=1)


class ServiceIdentityList(ContractModel):
    items: list[ServiceIdentityView]
    total: int = Field(ge=0)
    next_cursor: str | None


class CreateServiceIdentityRequest(ContractModel):
    external_subject: str = Field(min_length=1, max_length=512)
    business_key: str = Field(min_length=1, max_length=128)
    display_name: str = Field(min_length=1, max_length=256)
    credential_ref: str = Field(min_length=1, max_length=512)
    purpose: str = Field(min_length=1, max_length=256)


class UpdateServiceIdentityRequest(ContractModel):
    expected_version: int = Field(ge=1)
    purpose: str | None = Field(default=None, min_length=1, max_length=256)
    status: ResourceStatus | None = None
