"""M1 access-role, permission-policy, and assignment HTTP contracts."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import Field

from gridcrew_contracts.base import ContractModel
from gridcrew_contracts.platform import ResourceStatus


class PolicyReference(ContractModel):
    policy_id: UUID
    policy_version: int = Field(ge=1)


class AccessRoleView(ContractModel):
    id: UUID
    tenant_id: UUID
    business_key: str
    name: str
    status: ResourceStatus
    version: int = Field(ge=1)
    policy_bindings: list[PolicyReference]


class AccessRoleList(ContractModel):
    items: list[AccessRoleView]
    total: int = Field(ge=0)
    next_cursor: str | None


class CreateAccessRoleRequest(ContractModel):
    business_key: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=256)
    policy_bindings: list[PolicyReference] = Field(min_length=1, max_length=64)
    reason: str = Field(min_length=1, max_length=512)


class UpdateAccessRoleRequest(ContractModel):
    expected_version: int = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=256)
    status: ResourceStatus | None = None
    reason: str = Field(min_length=1, max_length=512)


class PolicyVersionView(ContractModel):
    policy_id: UUID
    version: int = Field(ge=1)
    effect: Literal["allow", "deny"]
    actions: list[str]
    conditions: dict[str, object]
    schema_version: int = Field(ge=1)
    checksum: str = Field(min_length=64, max_length=64)


class PolicyVersionList(ContractModel):
    items: list[PolicyVersionView]
    total: int = Field(ge=0)


class PermissionPolicyView(ContractModel):
    id: UUID
    tenant_id: UUID
    business_key: str
    current_version: int = Field(ge=1)


class PermissionPolicyList(ContractModel):
    items: list[PermissionPolicyView]
    total: int = Field(ge=0)
    next_cursor: str | None


class PermissionPolicyDetail(ContractModel):
    policy: PermissionPolicyView
    version: PolicyVersionView


class CreatePermissionPolicyRequest(ContractModel):
    business_key: str = Field(min_length=1, max_length=128)
    effect: Literal["allow", "deny"]
    actions: list[str] = Field(min_length=1, max_length=128)
    conditions: dict[str, object] = Field(default_factory=dict)
    schema_version: int = Field(default=1, ge=1)
    reason: str = Field(min_length=1, max_length=512)


class CreatePermissionPolicyVersionRequest(ContractModel):
    expected_current_version: int = Field(ge=1)
    effect: Literal["allow", "deny"]
    actions: list[str] = Field(min_length=1, max_length=128)
    conditions: dict[str, object] = Field(default_factory=dict)
    schema_version: int = Field(default=1, ge=1)
    reason: str = Field(min_length=1, max_length=512)


class RoleAssignmentView(ContractModel):
    id: UUID
    tenant_id: UUID
    principal_id: UUID
    role_id: UUID
    scope_type: Literal["tenant", "organization", "workspace"]
    organization_id: UUID | None
    workspace_id: UUID | None
    status: ResourceStatus
    version: int = Field(ge=1)


class RoleAssignmentList(ContractModel):
    items: list[RoleAssignmentView]
    total: int = Field(ge=0)
    next_cursor: str | None


class CreateRoleAssignmentRequest(ContractModel):
    principal_id: UUID
    role_id: UUID
    scope_type: Literal["tenant", "organization", "workspace"]
    organization_id: UUID | None = None
    workspace_id: UUID | None = None
    reason: str = Field(min_length=1, max_length=512)


class UpdateRoleAssignmentRequest(ContractModel):
    expected_version: int = Field(ge=1)
    status: ResourceStatus
    reason: str = Field(min_length=1, max_length=512)
