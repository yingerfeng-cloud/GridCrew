"""PostgreSQL authorization snapshot loader and independent denial audit writer."""

from __future__ import annotations

import asyncio
from collections import OrderedDict, deque
from collections.abc import Sequence
from datetime import UTC, datetime
from time import monotonic
from uuid import UUID, uuid4

from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationSnapshot,
    PolicyGrant,
    ScopeType,
)
from gridcrew_domain import ActorType
from sqlalchemy import literal, select, union_all
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from gridcrew_persistence.models import (
    AccessRole,
    DigitalEmployee,
    Organization,
    PermissionPolicy,
    PermissionPolicyVersion,
    Principal,
    RoleAssignment,
    RolePolicyBinding,
    SecurityAuditEvent,
    ServiceIdentity,
    Tenant,
    TenantMembership,
    Workspace,
)


class SqlAuthorizationReader:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    @classmethod
    def from_engine(cls, engine: AsyncEngine) -> SqlAuthorizationReader:
        return cls(async_sessionmaker(engine, expire_on_commit=False))

    async def load(
        self,
        *,
        principal_id: UUID,
        actor_type: ActorType,
        authentication_method: AuthenticationMethod,
        tenant_id: UUID,
        correlation_id: str,
        trace_id: str,
    ) -> AuthorizationSnapshot | None:
        async with self._session_factory() as session:
            membership_query = (
                select(TenantMembership)
                .join(Tenant, Tenant.id == TenantMembership.tenant_id)
                .join(Principal, Principal.id == TenantMembership.principal_id)
                .where(
                    TenantMembership.tenant_id == tenant_id,
                    TenantMembership.principal_id == principal_id,
                    TenantMembership.status == "active",
                    Tenant.status == "active",
                    Principal.status == "active",
                    Principal.actor_type == actor_type.value,
                )
            )
            if actor_type is ActorType.SERVICE:
                membership_query = membership_query.where(
                    select(ServiceIdentity.id)
                    .where(
                        ServiceIdentity.tenant_id == tenant_id,
                        ServiceIdentity.principal_id == principal_id,
                        ServiceIdentity.status == "active",
                    )
                    .exists()
                )
            elif actor_type is ActorType.DIGITAL_EMPLOYEE:
                membership_query = membership_query.where(
                    select(DigitalEmployee.id)
                    .where(
                        DigitalEmployee.tenant_id == tenant_id,
                        DigitalEmployee.principal_id == principal_id,
                        DigitalEmployee.status == "active",
                    )
                    .exists()
                )
            membership = await session.scalar(membership_query)
            if membership is None:
                return None

            rows = (
                await session.execute(
                    select(
                        RoleAssignment,
                        PermissionPolicyVersion,
                        AccessRole.business_key,
                        PermissionPolicy.business_key,
                    )
                    .join(
                        AccessRole,
                        (AccessRole.tenant_id == RoleAssignment.tenant_id)
                        & (AccessRole.id == RoleAssignment.role_id),
                    )
                    .join(
                        RolePolicyBinding,
                        (RolePolicyBinding.tenant_id == RoleAssignment.tenant_id)
                        & (RolePolicyBinding.role_id == RoleAssignment.role_id),
                    )
                    .join(
                        PermissionPolicyVersion,
                        (PermissionPolicyVersion.tenant_id == RolePolicyBinding.tenant_id)
                        & (PermissionPolicyVersion.policy_id == RolePolicyBinding.policy_id)
                        & (PermissionPolicyVersion.version == RolePolicyBinding.policy_version),
                    )
                    .join(
                        PermissionPolicy,
                        (PermissionPolicy.tenant_id == PermissionPolicyVersion.tenant_id)
                        & (PermissionPolicy.id == PermissionPolicyVersion.policy_id),
                    )
                    .where(
                        RoleAssignment.tenant_id == tenant_id,
                        RoleAssignment.principal_id == principal_id,
                        RoleAssignment.status == "active",
                        AccessRole.status == "active",
                    )
                    .order_by(
                        RoleAssignment.id,
                        PermissionPolicyVersion.policy_id,
                        PermissionPolicyVersion.version,
                    )
                )
            ).all()

            scopes: Sequence[tuple[str, UUID, UUID | None]] = (
                (
                    await session.execute(
                        union_all(
                            select(
                                literal("organization"), Organization.id, Organization.parent_id
                            ).where(Organization.tenant_id == tenant_id),
                            select(
                                literal("workspace"), Workspace.id, Workspace.organization_id
                            ).where(Workspace.tenant_id == tenant_id),
                        )
                    )
                )
                .tuples()
                .all()
            )
            organization_children: dict[UUID | None, set[UUID]] = {}
            workspaces_by_organization: dict[UUID, set[UUID]] = {}
            for kind, identity, parent_id in scopes:
                if kind == "organization":
                    organization_children.setdefault(parent_id, set()).add(identity)
                else:
                    assert parent_id is not None
                    workspaces_by_organization.setdefault(parent_id, set()).add(identity)

            grants: list[PolicyGrant] = []
            all_organizations: set[UUID] = set()
            all_workspaces: set[UUID] = set()
            for assignment, policy, system_key, policy_key in rows:
                scope_type = ScopeType(assignment.scope_type)
                organization_scope: frozenset[UUID] = frozenset()
                workspace_scope: frozenset[UUID] = frozenset()
                if scope_type is ScopeType.ORGANIZATION:
                    assert assignment.organization_id is not None
                    expanded = _organization_descendants(
                        assignment.organization_id, organization_children
                    )
                    organization_scope = frozenset(expanded)
                    workspace_scope = frozenset(
                        workspace_id
                        for organization_id in expanded
                        for workspace_id in workspaces_by_organization.get(organization_id, set())
                    )
                elif scope_type is ScopeType.WORKSPACE:
                    assert assignment.workspace_id is not None
                    workspace_scope = frozenset({assignment.workspace_id})
                all_organizations.update(organization_scope)
                all_workspaces.update(workspace_scope)
                grants.append(
                    PolicyGrant(
                        policy_id=policy.policy_id,
                        version=policy.version,
                        effect=policy.effect,
                        actions=tuple(
                            action for action in policy.actions if isinstance(action, str)
                        ),
                        conditions=policy.conditions,
                        schema_version=policy.schema_version,
                        checksum=policy.checksum,
                        scope_type=scope_type,
                        organization_scope=organization_scope,
                        workspace_scope=workspace_scope,
                        automatic_baseline=(
                            system_key
                            in {"tenant_admin", "member", "audit_reader", "service_subject"}
                            and policy_key == f"{system_key}-baseline"
                        ),
                    )
                )

            policy_versions = tuple(sorted({grant.reference for grant in grants}))
            return AuthorizationSnapshot(
                context=ActorContext(
                    principal_id=principal_id,
                    actor_type=actor_type,
                    authentication_method=authentication_method,
                    tenant_id=tenant_id,
                    membership_id=membership.id,
                    organization_scope=frozenset(all_organizations),
                    workspace_scope=frozenset(all_workspaces),
                    policy_versions=policy_versions,
                    correlation_id=correlation_id,
                    trace_id=trace_id,
                ),
                grants=tuple(grants),
            )


class SqlSecurityAuditWriter:
    """Write denials in their own transaction with a bounded in-process limiter."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        limit: int = 20,
        window_seconds: float = 60,
        max_sources: int = 1024,
    ) -> None:
        self._session_factory = session_factory
        self._limit = limit
        self._window_seconds = window_seconds
        self._max_sources = max_sources
        self._attempts: OrderedDict[tuple[str, str], deque[float]] = OrderedDict()
        self._lock = asyncio.Lock()

    @classmethod
    def from_engine(cls, engine: AsyncEngine) -> SqlSecurityAuditWriter:
        return cls(async_sessionmaker(engine, expire_on_commit=False))

    async def record_denial(
        self,
        *,
        context: ActorContext | None,
        category: str,
        source_fingerprint: str,
        correlation_id: str,
        trace_id: str,
    ) -> None:
        normalized_category = category[:128]
        normalized_fingerprint = source_fingerprint[:128]
        if not await self._accept(normalized_fingerprint, normalized_category):
            return
        async with self._session_factory() as session, session.begin():
            session.add(
                SecurityAuditEvent(
                    id=uuid4(),
                    tenant_id=context.tenant_id if context else None,
                    principal_id=context.principal_id if context else None,
                    category=normalized_category,
                    result="denied",
                    source_fingerprint=normalized_fingerprint,
                    correlation_id=correlation_id[:256],
                    trace_id=trace_id[:64],
                    occurred_at=datetime.now(UTC),
                )
            )

    async def _accept(self, source_fingerprint: str, category: str) -> bool:
        now = monotonic()
        key = (source_fingerprint, category)
        async with self._lock:
            attempts = self._attempts.setdefault(key, deque())
            while attempts and attempts[0] <= now - self._window_seconds:
                attempts.popleft()
            if len(attempts) >= self._limit:
                return False
            attempts.append(now)
            self._attempts.move_to_end(key)
            while len(self._attempts) > self._max_sources:
                self._attempts.popitem(last=False)
            return True


def _organization_descendants(root_id: UUID, children: dict[UUID | None, set[UUID]]) -> set[UUID]:
    resolved: set[UUID] = set()
    pending = [root_id]
    while pending:
        organization_id = pending.pop()
        if organization_id in resolved:
            continue
        resolved.add(organization_id)
        pending.extend(children.get(organization_id, set()))
    return resolved
