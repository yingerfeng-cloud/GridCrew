"""PostgreSQL authorization snapshot loader and independent denial audit writer."""

from __future__ import annotations

import asyncio
from collections import OrderedDict, deque
from datetime import UTC, datetime
from functools import lru_cache
from time import monotonic
from typing import Any
from uuid import UUID, uuid4

from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationSnapshot,
    PolicyGrant,
    ScopeType,
)
from gridcrew_domain import ActorType
from sqlalchemy import Integer, String, bindparam, literal, null, select, union_all
from sqlalchemy import cast as sql_cast
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from sqlalchemy.sql.selectable import CompoundSelect, Select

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

_AUTHORIZATION_FIELDS = (
    "record_id",
    "organization_id",
    "workspace_id",
    "policy_id",
    "scope_type",
    "version",
    "effect",
    "actions",
    "conditions",
    "schema_version",
    "checksum",
    "system_key",
    "policy_key",
)


@lru_cache(maxsize=8)
def _authorization_statement(actor_type: ActorType) -> CompoundSelect[Any]:
    """Reuse a parameterized expression; no subject values or authorization facts."""
    principal_id = bindparam("authorization_principal_id", type_=PGUUID)
    tenant_id = bindparam("authorization_tenant_id", type_=PGUUID)
    member = (
        select(TenantMembership.id, TenantMembership.tenant_id, TenantMembership.principal_id)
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
        member = member.where(
            select(ServiceIdentity.id)
            .where(
                ServiceIdentity.tenant_id == tenant_id,
                ServiceIdentity.principal_id == principal_id,
                ServiceIdentity.status == "active",
            )
            .exists()
        )
    elif actor_type is ActorType.DIGITAL_EMPLOYEE:
        member = member.where(
            select(DigitalEmployee.id)
            .where(
                DigitalEmployee.tenant_id == tenant_id,
                DigitalEmployee.principal_id == principal_id,
                DigitalEmployee.status == "active",
            )
            .exists()
        )
    valid = member.cte("valid_authorization_membership")
    types = (
        PGUUID,
        PGUUID,
        PGUUID,
        PGUUID,
        String,
        Integer,
        String,
        JSONB,
        JSONB,
        Integer,
        String,
        String,
        String,
    )

    def branch(kind: int, **values: Any) -> Select[Any]:
        return select(
            literal(kind).label("kind"),
            *(
                values.get(n, sql_cast(null(), t)).label(n)
                for n, t in zip(_AUTHORIZATION_FIELDS, types, strict=True)
            ),
        )

    membership = branch(0, record_id=valid.c.id).select_from(valid)
    grants = (
        branch(
            1,
            record_id=RoleAssignment.id,
            scope_type=RoleAssignment.scope_type,
            organization_id=RoleAssignment.organization_id,
            workspace_id=RoleAssignment.workspace_id,
            policy_id=PermissionPolicyVersion.policy_id,
            version=PermissionPolicyVersion.version,
            effect=PermissionPolicyVersion.effect,
            actions=PermissionPolicyVersion.actions,
            conditions=PermissionPolicyVersion.conditions,
            schema_version=PermissionPolicyVersion.schema_version,
            checksum=PermissionPolicyVersion.checksum,
            system_key=AccessRole.business_key,
            policy_key=PermissionPolicy.business_key,
        )
        .select_from(RoleAssignment)
        .join(
            valid,
            (valid.c.tenant_id == RoleAssignment.tenant_id)
            & (valid.c.principal_id == RoleAssignment.principal_id),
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
        .where(RoleAssignment.status == "active", AccessRole.status == "active")
    )
    organizations = (
        branch(2, record_id=Organization.id, organization_id=Organization.parent_id)
        .select_from(Organization)
        .join(valid, valid.c.tenant_id == Organization.tenant_id)
    )
    workspaces = (
        branch(3, record_id=Workspace.id, organization_id=Workspace.organization_id)
        .select_from(Workspace)
        .join(valid, valid.c.tenant_id == Workspace.tenant_id)
    )
    return union_all(membership, grants, organizations, workspaces)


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
        # Only the SQL expression is reused. Every call binds the actual subject
        # and reads membership, grants and scope facts in one new DB statement.
        async with self._session_factory() as session:
            rows = (
                (
                    await session.execute(
                        _authorization_statement(actor_type),
                        {
                            "authorization_principal_id": principal_id,
                            "authorization_tenant_id": tenant_id,
                        },
                    )
                )
                .mappings()
                .all()
            )
        membership_id: UUID | None = None
        grant_rows = []
        organization_children: dict[UUID | None, set[UUID]] = {}
        workspaces_by_organization: dict[UUID, set[UUID]] = {}
        for row in rows:
            if row["kind"] == 0:
                assert membership_id is None
                membership_id = row["record_id"]
            elif row["kind"] == 1:
                grant_rows.append(row)
            elif row["kind"] == 2:
                organization_children.setdefault(row["organization_id"], set()).add(
                    row["record_id"]
                )
            elif row["kind"] == 3:
                assert row["organization_id"] is not None
                workspaces_by_organization.setdefault(row["organization_id"], set()).add(
                    row["record_id"]
                )
            else:
                raise ValueError("Unknown server authorization row")
        if membership_id is None:
            assert not rows
            return None
        grants: list[PolicyGrant] = []
        all_organizations: set[UUID] = set()
        all_workspaces: set[UUID] = set()
        for row in sorted(
            grant_rows, key=lambda row: (row["record_id"], row["policy_id"], row["version"])
        ):
            scope_type = ScopeType(row["scope_type"])
            organization_scope: frozenset[UUID] = frozenset()
            workspace_scope: frozenset[UUID] = frozenset()
            if scope_type is ScopeType.ORGANIZATION:
                assert row["organization_id"] is not None
                expanded = _organization_descendants(row["organization_id"], organization_children)
                organization_scope = frozenset(expanded)
                workspace_scope = frozenset(
                    workspace_id
                    for organization_id in expanded
                    for workspace_id in workspaces_by_organization.get(organization_id, set())
                )
            elif scope_type is ScopeType.WORKSPACE:
                assert row["workspace_id"] is not None
                workspace_scope = frozenset({row["workspace_id"]})
            all_organizations.update(organization_scope)
            all_workspaces.update(workspace_scope)
            grants.append(
                PolicyGrant(
                    policy_id=row["policy_id"],
                    version=row["version"],
                    effect=row["effect"],
                    actions=tuple(action for action in row["actions"] if isinstance(action, str)),
                    conditions=row["conditions"],
                    schema_version=row["schema_version"],
                    checksum=row["checksum"],
                    scope_type=scope_type,
                    organization_scope=organization_scope,
                    workspace_scope=workspace_scope,
                    automatic_baseline=(
                        row["system_key"]
                        in {"tenant_admin", "member", "audit_reader", "service_subject"}
                        and row["policy_key"] == f"{row['system_key']}-baseline"
                    ),
                )
            )
        return AuthorizationSnapshot(
            context=ActorContext(
                principal_id=principal_id,
                actor_type=actor_type,
                authentication_method=authentication_method,
                tenant_id=tenant_id,
                membership_id=membership_id,
                organization_scope=frozenset(all_organizations),
                workspace_scope=frozenset(all_workspaces),
                policy_versions=tuple(sorted({grant.reference for grant in grants})),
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
