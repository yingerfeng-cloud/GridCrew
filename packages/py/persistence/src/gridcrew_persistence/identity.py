"""Transactional principal, membership, and service-identity persistence."""

from __future__ import annotations

from typing import cast
from uuid import UUID, uuid4

from gridcrew_application import (
    ActorContext,
    MutationMetadata,
    ResourceConflict,
    ResourceNotFound,
    VersionConflict,
)
from gridcrew_application.identity import (
    PrincipalRecord,
    ScopedMembershipRecord,
    ServiceIdentityRecord,
)
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from sqlalchemy.orm.exc import StaleDataError

from gridcrew_persistence.change_log import append_change, lock_idempotency, replay_result
from gridcrew_persistence.models import (
    ExternalIdentity,
    Organization,
    OrganizationMembership,
    Principal,
    ServiceIdentity,
    TenantMembership,
    Workspace,
    WorkspaceMembership,
)


class SqlIdentityStore:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    @classmethod
    def from_engine(cls, engine: AsyncEngine) -> SqlIdentityStore:
        return cls(async_sessionmaker(engine, expire_on_commit=False))

    async def list_principals(self, tenant_id: UUID) -> tuple[PrincipalRecord, ...]:
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    select(Principal, TenantMembership)
                    .join(TenantMembership, TenantMembership.principal_id == Principal.id)
                    .where(TenantMembership.tenant_id == tenant_id)
                    .order_by(Principal.display_name, Principal.id)
                )
            ).all()
            return tuple(_principal_record(principal, membership) for principal, membership in rows)

    async def get_principal(self, tenant_id: UUID, principal_id: UUID) -> PrincipalRecord | None:
        async with self._session_factory() as session:
            row = (
                await session.execute(
                    select(Principal, TenantMembership)
                    .join(TenantMembership, TenantMembership.principal_id == Principal.id)
                    .where(
                        TenantMembership.tenant_id == tenant_id,
                        Principal.id == principal_id,
                    )
                )
            ).one_or_none()
            return _principal_record(*row) if row else None

    async def update_tenant_membership(
        self,
        *,
        context: ActorContext,
        principal_id: UUID,
        expected_version: int,
        status: str,
        metadata: MutationMetadata,
    ) -> PrincipalRecord:
        try:
            async with self._session_factory() as session, session.begin():
                await lock_idempotency(session, context, metadata)
                replay = await replay_result(session, context, metadata, "tenant_membership")
                if replay is not None:
                    return _principal_from_payload(replay)
                row = (
                    await session.execute(
                        select(Principal, TenantMembership)
                        .join(TenantMembership, TenantMembership.principal_id == Principal.id)
                        .where(
                            TenantMembership.tenant_id == context.tenant_id,
                            Principal.id == principal_id,
                        )
                        .with_for_update(of=TenantMembership)
                    )
                ).one_or_none()
                if row is None:
                    raise ResourceNotFound("principal not found")
                principal, membership = row
                if membership.version != expected_version:
                    raise VersionConflict("tenant membership version does not match")
                before = _principal_payload(_principal_record(principal, membership))
                membership.status = status
                membership.updated_by = context.principal_id
                await session.flush()
                result = _principal_record(principal, membership)
                await append_change(
                    session,
                    context=context,
                    metadata=metadata,
                    object_type="tenant_membership",
                    object_id=membership.id,
                    object_version=membership.version,
                    result=_principal_payload(result),
                    before=before,
                    organization_id=None,
                    workspace_id=None,
                )
                return result
        except StaleDataError as error:
            raise VersionConflict("tenant membership version does not match") from error
        except IntegrityError as error:
            raise ResourceConflict("tenant membership conflicts with persisted facts") from error

    async def get_organization(self, tenant_id: UUID, organization_id: UUID) -> bool:
        async with self._session_factory() as session:
            value = await session.scalar(
                select(Organization.id).where(
                    Organization.tenant_id == tenant_id,
                    Organization.id == organization_id,
                )
            )
            return value is not None

    async def list_organization_memberships(
        self, tenant_id: UUID, organization_id: UUID
    ) -> tuple[ScopedMembershipRecord, ...]:
        async with self._session_factory() as session:
            models = (
                await session.scalars(
                    select(OrganizationMembership)
                    .where(
                        OrganizationMembership.tenant_id == tenant_id,
                        OrganizationMembership.organization_id == organization_id,
                    )
                    .order_by(OrganizationMembership.principal_id, OrganizationMembership.id)
                )
            ).all()
            return tuple(_organization_membership_record(model) for model in models)

    async def create_organization_membership(
        self,
        *,
        context: ActorContext,
        organization_id: UUID,
        principal_id: UUID,
        metadata: MutationMetadata,
    ) -> ScopedMembershipRecord:
        try:
            async with self._session_factory() as session, session.begin():
                await lock_idempotency(session, context, metadata)
                replay = await replay_result(session, context, metadata, "organization_membership")
                if replay is not None:
                    return _membership_from_payload(replay)
                await _require_active_membership(session, context.tenant_id, principal_id)
                model = OrganizationMembership(
                    id=uuid4(),
                    tenant_id=context.tenant_id,
                    organization_id=organization_id,
                    principal_id=principal_id,
                    status="active",
                    version=1,
                    created_by=context.principal_id,
                )
                session.add(model)
                await session.flush()
                result = _organization_membership_record(model)
                await append_change(
                    session,
                    context=context,
                    metadata=metadata,
                    object_type="organization_membership",
                    object_id=result.id,
                    object_version=result.version,
                    result=_membership_payload(result),
                    before=None,
                    organization_id=organization_id,
                    workspace_id=None,
                )
                return result
        except IntegrityError as error:
            raise ResourceConflict(
                "organization membership conflicts with persisted facts"
            ) from error

    async def update_organization_membership(
        self,
        *,
        context: ActorContext,
        organization_id: UUID,
        principal_id: UUID,
        expected_version: int,
        status: str,
        metadata: MutationMetadata,
    ) -> ScopedMembershipRecord:
        return await self._update_scoped_membership(
            is_organization=True,
            context=context,
            scope_id=organization_id,
            principal_id=principal_id,
            expected_version=expected_version,
            status=status,
            metadata=metadata,
        )

    async def get_workspace_scope(self, tenant_id: UUID, workspace_id: UUID) -> UUID | None:
        async with self._session_factory() as session:
            return cast(
                UUID | None,
                await session.scalar(
                    select(Workspace.organization_id).where(
                        Workspace.tenant_id == tenant_id,
                        Workspace.id == workspace_id,
                    )
                ),
            )

    async def list_workspace_memberships(
        self, tenant_id: UUID, workspace_id: UUID
    ) -> tuple[ScopedMembershipRecord, ...]:
        async with self._session_factory() as session:
            models = (
                await session.scalars(
                    select(WorkspaceMembership)
                    .where(
                        WorkspaceMembership.tenant_id == tenant_id,
                        WorkspaceMembership.workspace_id == workspace_id,
                    )
                    .order_by(WorkspaceMembership.principal_id, WorkspaceMembership.id)
                )
            ).all()
            return tuple(_workspace_membership_record(model) for model in models)

    async def create_workspace_membership(
        self,
        *,
        context: ActorContext,
        workspace_id: UUID,
        principal_id: UUID,
        metadata: MutationMetadata,
    ) -> ScopedMembershipRecord:
        try:
            async with self._session_factory() as session, session.begin():
                await lock_idempotency(session, context, metadata)
                replay = await replay_result(session, context, metadata, "workspace_membership")
                if replay is not None:
                    return _membership_from_payload(replay)
                await _require_active_membership(session, context.tenant_id, principal_id)
                model = WorkspaceMembership(
                    id=uuid4(),
                    tenant_id=context.tenant_id,
                    workspace_id=workspace_id,
                    principal_id=principal_id,
                    status="active",
                    version=1,
                    created_by=context.principal_id,
                )
                session.add(model)
                await session.flush()
                result = _workspace_membership_record(model)
                organization_id = await session.scalar(
                    select(Workspace.organization_id).where(
                        Workspace.tenant_id == context.tenant_id,
                        Workspace.id == workspace_id,
                    )
                )
                await append_change(
                    session,
                    context=context,
                    metadata=metadata,
                    object_type="workspace_membership",
                    object_id=result.id,
                    object_version=result.version,
                    result=_membership_payload(result),
                    before=None,
                    organization_id=organization_id,
                    workspace_id=workspace_id,
                )
                return result
        except IntegrityError as error:
            raise ResourceConflict("workspace membership conflicts with persisted facts") from error

    async def update_workspace_membership(
        self,
        *,
        context: ActorContext,
        workspace_id: UUID,
        principal_id: UUID,
        expected_version: int,
        status: str,
        metadata: MutationMetadata,
    ) -> ScopedMembershipRecord:
        return await self._update_scoped_membership(
            is_organization=False,
            context=context,
            scope_id=workspace_id,
            principal_id=principal_id,
            expected_version=expected_version,
            status=status,
            metadata=metadata,
        )

    async def _update_scoped_membership(
        self,
        *,
        is_organization: bool,
        context: ActorContext,
        scope_id: UUID,
        principal_id: UUID,
        expected_version: int,
        status: str,
        metadata: MutationMetadata,
    ) -> ScopedMembershipRecord:
        object_type = "organization_membership" if is_organization else "workspace_membership"
        try:
            async with self._session_factory() as session, session.begin():
                await lock_idempotency(session, context, metadata)
                replay = await replay_result(session, context, metadata, object_type)
                if replay is not None:
                    return _membership_from_payload(replay)
                model: OrganizationMembership | WorkspaceMembership | None
                if is_organization:
                    model = await session.scalar(
                        select(OrganizationMembership)
                        .where(
                            OrganizationMembership.tenant_id == context.tenant_id,
                            OrganizationMembership.organization_id == scope_id,
                            OrganizationMembership.principal_id == principal_id,
                        )
                        .with_for_update()
                    )
                else:
                    model = await session.scalar(
                        select(WorkspaceMembership)
                        .where(
                            WorkspaceMembership.tenant_id == context.tenant_id,
                            WorkspaceMembership.workspace_id == scope_id,
                            WorkspaceMembership.principal_id == principal_id,
                        )
                        .with_for_update()
                    )
                if model is None:
                    raise ResourceNotFound(f"{object_type.replace('_', ' ')} not found")
                if model.version != expected_version:
                    raise VersionConflict(f"{object_type.replace('_', ' ')} version does not match")
                before_record = (
                    _organization_membership_record(model)
                    if isinstance(model, OrganizationMembership)
                    else _workspace_membership_record(model)
                )
                model.status = status
                await session.flush()
                result = (
                    _organization_membership_record(model)
                    if isinstance(model, OrganizationMembership)
                    else _workspace_membership_record(model)
                )
                organization_id = (
                    scope_id
                    if is_organization
                    else await session.scalar(
                        select(Workspace.organization_id).where(
                            Workspace.tenant_id == context.tenant_id,
                            Workspace.id == scope_id,
                        )
                    )
                )
                await append_change(
                    session,
                    context=context,
                    metadata=metadata,
                    object_type=object_type,
                    object_id=result.id,
                    object_version=result.version,
                    result=_membership_payload(result),
                    before=_membership_payload(before_record),
                    organization_id=organization_id,
                    workspace_id=None if is_organization else scope_id,
                )
                return result
        except StaleDataError as error:
            raise VersionConflict(
                f"{object_type.replace('_', ' ')} version does not match"
            ) from error
        except IntegrityError as error:
            raise ResourceConflict(f"{object_type.replace('_', ' ')} conflicts") from error

    async def list_service_identities(self, tenant_id: UUID) -> tuple[ServiceIdentityRecord, ...]:
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    select(ServiceIdentity, Principal)
                    .join(Principal, Principal.id == ServiceIdentity.principal_id)
                    .where(ServiceIdentity.tenant_id == tenant_id)
                    .order_by(ServiceIdentity.business_key, ServiceIdentity.id)
                )
            ).all()
            return tuple(
                _service_identity_record(identity, principal) for identity, principal in rows
            )

    async def get_service_identity(
        self, tenant_id: UUID, service_identity_id: UUID
    ) -> ServiceIdentityRecord | None:
        async with self._session_factory() as session:
            row = (
                await session.execute(
                    select(ServiceIdentity, Principal)
                    .join(Principal, Principal.id == ServiceIdentity.principal_id)
                    .where(
                        ServiceIdentity.tenant_id == tenant_id,
                        ServiceIdentity.id == service_identity_id,
                    )
                )
            ).one_or_none()
            return _service_identity_record(*row) if row else None

    async def create_service_identity(
        self,
        *,
        context: ActorContext,
        issuer: str,
        subject: str,
        business_key: str,
        display_name: str,
        credential_ref: str,
        purpose: str,
        metadata: MutationMetadata,
    ) -> ServiceIdentityRecord:
        try:
            async with self._session_factory() as session, session.begin():
                await lock_idempotency(session, context, metadata)
                replay = await replay_result(session, context, metadata, "service_identity")
                if replay is not None:
                    return _service_identity_from_payload(replay)
                principal_id = uuid4()
                principal = Principal(
                    id=principal_id,
                    actor_type="service",
                    status="active",
                    display_name=display_name,
                    version=1,
                )
                membership = TenantMembership(
                    id=uuid4(),
                    tenant_id=context.tenant_id,
                    principal_id=principal_id,
                    status="active",
                    version=1,
                    created_by=context.principal_id,
                    updated_by=context.principal_id,
                )
                identity = ServiceIdentity(
                    id=uuid4(),
                    tenant_id=context.tenant_id,
                    principal_id=principal_id,
                    business_key=business_key,
                    credential_ref=credential_ref,
                    purpose=purpose,
                    status="active",
                    version=1,
                    created_by=context.principal_id,
                    updated_by=context.principal_id,
                )
                # These domain models intentionally do not expose ORM relationships.
                # Flush each FK layer explicitly so SQLAlchemy cannot reorder the
                # independent inserts ahead of their referenced business facts.
                session.add(principal)
                await session.flush()
                session.add(membership)
                await session.flush()
                session.add_all(
                    [
                        identity,
                        ExternalIdentity(
                            id=uuid4(),
                            issuer=issuer,
                            subject=subject,
                            principal_id=principal_id,
                            last_authenticated_at=None,
                        ),
                    ]
                )
                await session.flush()
                result = _service_identity_record(identity, principal)
                await append_change(
                    session,
                    context=context,
                    metadata=metadata,
                    object_type="service_identity",
                    object_id=result.id,
                    object_version=result.version,
                    result=_service_identity_payload(result),
                    before=None,
                    organization_id=None,
                    workspace_id=None,
                )
                return result
        except IntegrityError as error:
            raise ResourceConflict("service identity conflicts with persisted facts") from error

    async def update_service_identity(
        self,
        *,
        context: ActorContext,
        service_identity_id: UUID,
        expected_version: int,
        purpose: str | None,
        status: str | None,
        metadata: MutationMetadata,
    ) -> ServiceIdentityRecord:
        try:
            async with self._session_factory() as session, session.begin():
                await lock_idempotency(session, context, metadata)
                replay = await replay_result(session, context, metadata, "service_identity")
                if replay is not None:
                    return _service_identity_from_payload(replay)
                row = (
                    await session.execute(
                        select(ServiceIdentity, Principal)
                        .join(Principal, Principal.id == ServiceIdentity.principal_id)
                        .where(
                            ServiceIdentity.tenant_id == context.tenant_id,
                            ServiceIdentity.id == service_identity_id,
                        )
                        .with_for_update(of=ServiceIdentity)
                    )
                ).one_or_none()
                if row is None:
                    raise ResourceNotFound("service identity not found")
                identity, principal = row
                if identity.version != expected_version:
                    raise VersionConflict("service identity version does not match")
                before = _service_identity_payload(_service_identity_record(identity, principal))
                if purpose is not None:
                    identity.purpose = purpose
                if status is not None:
                    identity.status = status
                identity.updated_by = context.principal_id
                await session.flush()
                result = _service_identity_record(identity, principal)
                await append_change(
                    session,
                    context=context,
                    metadata=metadata,
                    object_type="service_identity",
                    object_id=result.id,
                    object_version=result.version,
                    result=_service_identity_payload(result),
                    before=before,
                    organization_id=None,
                    workspace_id=None,
                )
                return result
        except StaleDataError as error:
            raise VersionConflict("service identity version does not match") from error
        except IntegrityError as error:
            raise ResourceConflict("service identity conflicts with persisted facts") from error


async def _require_active_membership(
    session: AsyncSession, tenant_id: UUID, principal_id: UUID
) -> None:
    membership = await session.scalar(
        select(TenantMembership)
        .where(
            TenantMembership.tenant_id == tenant_id,
            TenantMembership.principal_id == principal_id,
            TenantMembership.status == "active",
        )
        .with_for_update()
    )
    if membership is None:
        raise ResourceNotFound("principal not found")


def _principal_record(principal: Principal, membership: TenantMembership) -> PrincipalRecord:
    return PrincipalRecord(
        id=principal.id,
        actor_type=principal.actor_type,
        display_name=principal.display_name,
        status=principal.status,
        version=principal.version,
        membership_status=membership.status,
        membership_version=membership.version,
    )


def _organization_membership_record(model: OrganizationMembership) -> ScopedMembershipRecord:
    return ScopedMembershipRecord(
        id=model.id,
        tenant_id=model.tenant_id,
        scope_id=model.organization_id,
        principal_id=model.principal_id,
        status=model.status,
        version=model.version,
    )


def _workspace_membership_record(model: WorkspaceMembership) -> ScopedMembershipRecord:
    return ScopedMembershipRecord(
        id=model.id,
        tenant_id=model.tenant_id,
        scope_id=model.workspace_id,
        principal_id=model.principal_id,
        status=model.status,
        version=model.version,
    )


def _service_identity_record(
    identity: ServiceIdentity, principal: Principal
) -> ServiceIdentityRecord:
    return ServiceIdentityRecord(
        id=identity.id,
        tenant_id=identity.tenant_id,
        principal_id=identity.principal_id,
        business_key=identity.business_key,
        display_name=principal.display_name,
        purpose=identity.purpose,
        status=identity.status,
        version=identity.version,
    )


def _principal_payload(record: PrincipalRecord) -> dict[str, object]:
    return {
        "id": str(record.id),
        "actor_type": record.actor_type,
        "display_name": record.display_name,
        "status": record.status,
        "version": record.version,
        "membership_status": record.membership_status,
        "membership_version": record.membership_version,
    }


def _membership_payload(record: ScopedMembershipRecord) -> dict[str, object]:
    return {
        "id": str(record.id),
        "tenant_id": str(record.tenant_id),
        "scope_id": str(record.scope_id),
        "principal_id": str(record.principal_id),
        "status": record.status,
        "version": record.version,
    }


def _service_identity_payload(record: ServiceIdentityRecord) -> dict[str, object]:
    return {
        "id": str(record.id),
        "tenant_id": str(record.tenant_id),
        "principal_id": str(record.principal_id),
        "business_key": record.business_key,
        "display_name": record.display_name,
        "purpose": record.purpose,
        "status": record.status,
        "version": record.version,
    }


def _principal_from_payload(payload: dict[str, object]) -> PrincipalRecord:
    return PrincipalRecord(
        id=UUID(str(payload["id"])),
        actor_type=str(payload["actor_type"]),
        display_name=str(payload["display_name"]),
        status=str(payload["status"]),
        version=int(cast(int, payload["version"])),
        membership_status=str(payload["membership_status"]),
        membership_version=int(cast(int, payload["membership_version"])),
    )


def _membership_from_payload(payload: dict[str, object]) -> ScopedMembershipRecord:
    return ScopedMembershipRecord(
        id=UUID(str(payload["id"])),
        tenant_id=UUID(str(payload["tenant_id"])),
        scope_id=UUID(str(payload["scope_id"])),
        principal_id=UUID(str(payload["principal_id"])),
        status=str(payload["status"]),
        version=int(cast(int, payload["version"])),
    )


def _service_identity_from_payload(payload: dict[str, object]) -> ServiceIdentityRecord:
    return ServiceIdentityRecord(
        id=UUID(str(payload["id"])),
        tenant_id=UUID(str(payload["tenant_id"])),
        principal_id=UUID(str(payload["principal_id"])),
        business_key=str(payload["business_key"]),
        display_name=str(payload["display_name"]),
        purpose=str(payload["purpose"]),
        status=str(payload["status"]),
        version=int(cast(int, payload["version"])),
    )
