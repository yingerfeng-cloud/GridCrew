"""Authorization inputs produced only after authentication and database lookup."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

from gridcrew_domain import ActorType, TenantScope


class AuthenticationMethod(StrEnum):
    BROWSER_SESSION = "browser_session"
    SERVICE_BEARER = "service_bearer"
    TRUSTED_SYSTEM = "trusted_system"


class ScopeType(StrEnum):
    TENANT = "tenant"
    ORGANIZATION = "organization"
    WORKSPACE = "workspace"


@dataclass(frozen=True, slots=True)
class ActorContext:
    principal_id: UUID
    actor_type: ActorType
    authentication_method: AuthenticationMethod
    tenant_id: UUID
    membership_id: UUID
    organization_scope: frozenset[UUID] = frozenset()
    workspace_scope: frozenset[UUID] = frozenset()
    policy_versions: tuple[str, ...] = ()
    correlation_id: str = ""
    trace_id: str = ""
    # Observability only, populated by the server boundary after authorization.
    trace_parent: str | None = None

    def __post_init__(self) -> None:
        TenantScope(self.tenant_id)
        if self.principal_id.int == 0 or self.membership_id.int == 0:
            raise ValueError("principal and membership IDs must not be nil")
        if not self.correlation_id.strip() or not self.trace_id.strip():
            raise ValueError("correlation_id and trace_id are required")


@dataclass(frozen=True, slots=True)
class ResourceScope:
    tenant_id: UUID
    organization_id: UUID | None = None
    workspace_id: UUID | None = None

    def __post_init__(self) -> None:
        TenantScope(self.tenant_id)
        if self.workspace_id is not None and self.workspace_id.int == 0:
            raise ValueError("workspace_id must not be nil")
        if self.organization_id is not None and self.organization_id.int == 0:
            raise ValueError("organization_id must not be nil")


@dataclass(frozen=True, slots=True)
class AuthorizationRequest:
    action: str
    resource_type: str
    resource_id: UUID | None
    scope: ResourceScope

    def __post_init__(self) -> None:
        if not self.action.strip() or not self.resource_type.strip():
            raise ValueError("authorization action and resource type are required")


@dataclass(frozen=True, slots=True)
class AuthorizationDecision:
    allowed: bool
    policy_versions: tuple[str, ...]
    reason_code: str

    def __post_init__(self) -> None:
        if not self.reason_code.strip():
            raise ValueError("authorization decisions require a reason code")
