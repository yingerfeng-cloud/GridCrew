"""PostgreSQL-backed authentication transaction and session store."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from gridcrew_persistence.models import (
    BrowserLoginTransaction,
    BrowserSession,
    ExternalIdentity,
    Principal,
    ServiceIdentity,
    Tenant,
    TenantMembership,
    UserProfile,
)


@dataclass(frozen=True, slots=True)
class StoredLoginTransaction:
    nonce: str
    pkce_verifier: str
    redirect_uri: str


@dataclass(frozen=True, slots=True)
class AccessibleTenant:
    tenant_id: UUID
    business_key: str
    name: str


@dataclass(frozen=True, slots=True)
class AuthenticatedIdentity:
    principal_id: UUID
    actor_type: str
    display_name: str
    selected_tenant_id: UUID | None
    tenants: tuple[AccessibleTenant, ...]
    csrf_hash: bytes | None = None


class AuthenticationStore:
    """Small atomic operations used by the authentication boundary."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    @classmethod
    def from_engine(cls, engine: AsyncEngine) -> AuthenticationStore:
        return cls(async_sessionmaker(engine, expire_on_commit=False))

    async def create_login_transaction(
        self,
        *,
        state_hash: bytes,
        browser_binding_hash: bytes,
        nonce: str,
        pkce_verifier: str,
        redirect_uri: str,
        expires_at: datetime,
    ) -> None:
        async with self._session_factory() as session, session.begin():
            session.add(
                BrowserLoginTransaction(
                    id=uuid4(),
                    state_hash=state_hash,
                    browser_binding_hash=browser_binding_hash,
                    nonce=nonce,
                    pkce_verifier=pkce_verifier,
                    redirect_uri=redirect_uri,
                    expires_at=expires_at,
                )
            )

    async def consume_login_transaction(
        self,
        *,
        state_hash: bytes,
        browser_binding_hash: bytes,
        now: datetime,
    ) -> StoredLoginTransaction | None:
        async with self._session_factory() as session, session.begin():
            transaction = await session.scalar(
                select(BrowserLoginTransaction)
                .where(
                    BrowserLoginTransaction.state_hash == state_hash,
                    BrowserLoginTransaction.browser_binding_hash == browser_binding_hash,
                    BrowserLoginTransaction.consumed_at.is_(None),
                    BrowserLoginTransaction.expires_at > now,
                )
                .with_for_update()
            )
            if transaction is None:
                return None
            transaction.consumed_at = now
            return StoredLoginTransaction(
                nonce=transaction.nonce,
                pkce_verifier=transaction.pkce_verifier,
                redirect_uri=transaction.redirect_uri,
            )

    async def resolve_human_identity(
        self, *, issuer: str, subject: str, now: datetime
    ) -> AuthenticatedIdentity | None:
        async with self._session_factory() as session, session.begin():
            row = (
                await session.execute(
                    select(Principal, ExternalIdentity, UserProfile)
                    .join(ExternalIdentity, ExternalIdentity.principal_id == Principal.id)
                    .outerjoin(UserProfile, UserProfile.principal_id == Principal.id)
                    .where(
                        ExternalIdentity.issuer == issuer,
                        ExternalIdentity.subject == subject,
                        Principal.actor_type == "human",
                        Principal.status == "active",
                    )
                    .with_for_update(of=ExternalIdentity)
                )
            ).one_or_none()
            if row is None:
                return None
            principal, external_identity, profile = row
            external_identity.last_authenticated_at = now
            tenants = await self._active_tenants(session, principal.id)
            if not tenants:
                return None
            return AuthenticatedIdentity(
                principal_id=principal.id,
                actor_type=principal.actor_type,
                display_name=profile.display_name if profile else principal.display_name,
                selected_tenant_id=tenants[0].tenant_id if len(tenants) == 1 else None,
                tenants=tenants,
            )

    async def resolve_service_identity(
        self,
        *,
        issuer: str,
        subject: str,
        tenant_id: UUID,
        now: datetime,
    ) -> AuthenticatedIdentity | None:
        async with self._session_factory() as session, session.begin():
            row = (
                await session.execute(
                    select(Principal, ExternalIdentity)
                    .join(ExternalIdentity, ExternalIdentity.principal_id == Principal.id)
                    .join(
                        TenantMembership,
                        TenantMembership.principal_id == Principal.id,
                    )
                    .join(
                        ServiceIdentity,
                        (ServiceIdentity.principal_id == Principal.id)
                        & (ServiceIdentity.tenant_id == TenantMembership.tenant_id),
                    )
                    .join(Tenant, Tenant.id == TenantMembership.tenant_id)
                    .where(
                        ExternalIdentity.issuer == issuer,
                        ExternalIdentity.subject == subject,
                        Principal.actor_type == "service",
                        Principal.status == "active",
                        TenantMembership.tenant_id == tenant_id,
                        TenantMembership.status == "active",
                        ServiceIdentity.status == "active",
                        Tenant.status == "active",
                    )
                    .with_for_update(of=ExternalIdentity)
                )
            ).one_or_none()
            if row is None:
                return None
            principal, external_identity = row
            external_identity.last_authenticated_at = now
            tenants = await self._active_tenants(session, principal.id)
            return AuthenticatedIdentity(
                principal_id=principal.id,
                actor_type=principal.actor_type,
                display_name=principal.display_name,
                selected_tenant_id=tenant_id,
                tenants=tenants,
            )

    async def create_browser_session(
        self,
        *,
        session_hash: bytes,
        identity: AuthenticatedIdentity,
        csrf_hash: bytes,
        idle_expires_at: datetime,
        absolute_expires_at: datetime,
        now: datetime,
    ) -> None:
        async with self._session_factory() as session, session.begin():
            session.add(
                BrowserSession(
                    id=uuid4(),
                    session_hash=session_hash,
                    principal_id=identity.principal_id,
                    selected_tenant_id=identity.selected_tenant_id,
                    csrf_hash=csrf_hash,
                    idle_expires_at=idle_expires_at,
                    absolute_expires_at=absolute_expires_at,
                    last_seen_at=now,
                )
            )

    async def authenticate_browser_session(
        self,
        *,
        session_hash: bytes,
        now: datetime,
        next_idle_expires_at: datetime,
    ) -> AuthenticatedIdentity | None:
        async with self._session_factory() as session, session.begin():
            row = (
                await session.execute(
                    select(BrowserSession, Principal, UserProfile)
                    .join(Principal, Principal.id == BrowserSession.principal_id)
                    .outerjoin(UserProfile, UserProfile.principal_id == Principal.id)
                    .where(
                        BrowserSession.session_hash == session_hash,
                        BrowserSession.revoked_at.is_(None),
                        BrowserSession.idle_expires_at > now,
                        BrowserSession.absolute_expires_at > now,
                        Principal.actor_type == "human",
                        Principal.status == "active",
                    )
                    .with_for_update(of=BrowserSession)
                )
            ).one_or_none()
            if row is None:
                return None
            browser_session, principal, profile = row
            tenants = await self._active_tenants(session, principal.id)
            if not tenants:
                return None
            tenant_ids = {item.tenant_id for item in tenants}
            selected_tenant = browser_session.selected_tenant_id
            if selected_tenant is not None and selected_tenant not in tenant_ids:
                return None
            browser_session.last_seen_at = now
            browser_session.idle_expires_at = min(
                next_idle_expires_at, browser_session.absolute_expires_at
            )
            return AuthenticatedIdentity(
                principal_id=principal.id,
                actor_type=principal.actor_type,
                display_name=profile.display_name if profile else principal.display_name,
                selected_tenant_id=selected_tenant,
                tenants=tenants,
                csrf_hash=browser_session.csrf_hash,
            )

    async def rotate_csrf(self, *, session_hash: bytes, csrf_hash: bytes, now: datetime) -> bool:
        async with self._session_factory() as session, session.begin():
            result = await session.execute(
                update(BrowserSession)
                .where(
                    BrowserSession.session_hash == session_hash,
                    BrowserSession.revoked_at.is_(None),
                    BrowserSession.idle_expires_at > now,
                    BrowserSession.absolute_expires_at > now,
                )
                .values(csrf_hash=csrf_hash)
            )
            return bool(getattr(result, "rowcount", 0))

    async def select_tenant(
        self, *, session_hash: bytes, principal_id: UUID, tenant_id: UUID, now: datetime
    ) -> bool:
        async with self._session_factory() as session, session.begin():
            active_membership = await session.scalar(
                select(TenantMembership.id)
                .join(Tenant, Tenant.id == TenantMembership.tenant_id)
                .where(
                    TenantMembership.principal_id == principal_id,
                    TenantMembership.tenant_id == tenant_id,
                    TenantMembership.status == "active",
                    Tenant.status == "active",
                )
            )
            if active_membership is None:
                return False
            result = await session.execute(
                update(BrowserSession)
                .where(
                    BrowserSession.session_hash == session_hash,
                    BrowserSession.principal_id == principal_id,
                    BrowserSession.revoked_at.is_(None),
                    BrowserSession.idle_expires_at > now,
                    BrowserSession.absolute_expires_at > now,
                )
                .values(selected_tenant_id=tenant_id)
            )
            return bool(getattr(result, "rowcount", 0))

    async def revoke_session(self, *, session_hash: bytes, now: datetime) -> bool:
        async with self._session_factory() as session, session.begin():
            result = await session.execute(
                update(BrowserSession)
                .where(
                    BrowserSession.session_hash == session_hash,
                    BrowserSession.revoked_at.is_(None),
                )
                .values(revoked_at=now)
            )
            return bool(getattr(result, "rowcount", 0))

    @staticmethod
    async def _active_tenants(
        session: AsyncSession, principal_id: UUID
    ) -> tuple[AccessibleTenant, ...]:
        rows = (
            await session.execute(
                select(Tenant.id, Tenant.business_key, Tenant.name)
                .join(TenantMembership, TenantMembership.tenant_id == Tenant.id)
                .where(
                    TenantMembership.principal_id == principal_id,
                    TenantMembership.status == "active",
                    Tenant.status == "active",
                )
                .order_by(Tenant.business_key, Tenant.id)
            )
        ).all()
        return tuple(
            AccessibleTenant(tenant_id=row.id, business_key=row.business_key, name=row.name)
            for row in rows
        )
