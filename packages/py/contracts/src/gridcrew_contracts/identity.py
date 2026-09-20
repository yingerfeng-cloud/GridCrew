"""Authentication and current-principal HTTP contracts."""

from __future__ import annotations

from uuid import UUID

from gridcrew_contracts.base import ContractModel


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


class TenantList(ContractModel):
    tenants: list[TenantAccess]


class SelectTenantRequest(ContractModel):
    tenant_id: UUID


class LogoutResult(ContractModel):
    revoked: bool = True
    idp_logout_url: str | None = None
