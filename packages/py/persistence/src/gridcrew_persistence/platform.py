"""Transactional tenant, organization, and workspace command store."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import cast
from uuid import UUID, uuid4

from gridcrew_application import (
    ActorContext,
    IdempotencyConflict,
    MutationMetadata,
    OrganizationRecord,
    ResourceConflict,
    ResourceNotFound,
    TenantRecord,
    VersionConflict,
    WorkspaceRecord,
)
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from sqlalchemy.orm.exc import StaleDataError

from gridcrew_persistence.models import (
    AuditEvent,
    Organization,
    OutboxEvent,
    Tenant,
    Workspace,
)


class SqlPlatformStore:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        failure_injector: Callable[[str], None] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._failure_injector = failure_injector

    @classmethod
    def from_engine(cls, engine: AsyncEngine) -> SqlPlatformStore:
        return cls(async_sessionmaker(engine, expire_on_commit=False))

    async def get_tenant(self, tenant_id: UUID) -> TenantRecord | None:
        async with self._session_factory() as session:
            model = await session.scalar(select(Tenant).where(Tenant.id == tenant_id))
            return _tenant_record(model) if model else None

    async def update_tenant(
        self,
        *,
        context: ActorContext,
        expected_version: int,
        name: str | None,
        status: str | None,
        metadata: MutationMetadata,
    ) -> TenantRecord:
        try:
            async with self._session_factory() as session, session.begin():
                await _lock_idempotency(session, context, metadata)
                replay = await _replay(session, context, metadata, "tenant")
                if replay is not None:
                    return _tenant_from_payload(replay)
                model = await session.scalar(
                    select(Tenant).where(Tenant.id == context.tenant_id).with_for_update()
                )
                if model is None:
                    raise ResourceNotFound("tenant not found")
                if model.version != expected_version:
                    raise VersionConflict("tenant version does not match")
                before = _tenant_payload(_tenant_record(model))
                if name is not None:
                    model.name = name
                if status is not None:
                    model.status = status
                model.updated_by = context.principal_id
                await session.flush()
                result = _tenant_record(model)
                self._fail("after_fact")
                await _append_change(
                    session,
                    context=context,
                    metadata=metadata,
                    object_type="tenant",
                    record=result,
                    before=before,
                    organization_id=None,
                    workspace_id=None,
                )
                return result
        except StaleDataError as error:
            raise VersionConflict("tenant version does not match") from error
        except IntegrityError as error:
            raise ResourceConflict("tenant update conflicts with persisted facts") from error

    async def get_organization(
        self, tenant_id: UUID, organization_id: UUID
    ) -> OrganizationRecord | None:
        async with self._session_factory() as session:
            model = await session.scalar(
                select(Organization).where(
                    Organization.tenant_id == tenant_id,
                    Organization.id == organization_id,
                )
            )
            return _organization_record(model) if model else None

    async def list_organizations(self, tenant_id: UUID) -> tuple[OrganizationRecord, ...]:
        async with self._session_factory() as session:
            models = (
                await session.scalars(
                    select(Organization)
                    .where(Organization.tenant_id == tenant_id)
                    .order_by(Organization.business_key, Organization.id)
                )
            ).all()
            return tuple(_organization_record(model) for model in models)

    async def create_organization(
        self,
        *,
        context: ActorContext,
        business_key: str,
        name: str,
        parent_id: UUID | None,
        metadata: MutationMetadata,
    ) -> OrganizationRecord:
        try:
            async with self._session_factory() as session, session.begin():
                await _lock_idempotency(session, context, metadata)
                replay = await _replay(session, context, metadata, "organization")
                if replay is not None:
                    return _organization_from_payload(replay)
                model = Organization(
                    id=uuid4(),
                    tenant_id=context.tenant_id,
                    business_key=business_key,
                    name=name,
                    parent_id=parent_id,
                    status="active",
                    version=1,
                    created_by=context.principal_id,
                    updated_by=context.principal_id,
                )
                session.add(model)
                await session.flush()
                result = _organization_record(model)
                self._fail("after_fact")
                await _append_change(
                    session,
                    context=context,
                    metadata=metadata,
                    object_type="organization",
                    record=result,
                    before=None,
                    organization_id=result.id,
                    workspace_id=None,
                )
                return result
        except IntegrityError as error:
            raise ResourceConflict("organization conflicts with persisted facts") from error

    async def update_organization(
        self,
        *,
        context: ActorContext,
        organization_id: UUID,
        expected_version: int,
        name: str | None,
        status: str | None,
        metadata: MutationMetadata,
    ) -> OrganizationRecord:
        try:
            async with self._session_factory() as session, session.begin():
                await _lock_idempotency(session, context, metadata)
                replay = await _replay(session, context, metadata, "organization")
                if replay is not None:
                    return _organization_from_payload(replay)
                model = await session.scalar(
                    select(Organization)
                    .where(
                        Organization.tenant_id == context.tenant_id,
                        Organization.id == organization_id,
                    )
                    .with_for_update()
                )
                if model is None:
                    raise ResourceNotFound("organization not found")
                if model.version != expected_version:
                    raise VersionConflict("organization version does not match")
                before = _organization_payload(_organization_record(model))
                if name is not None:
                    model.name = name
                if status is not None:
                    model.status = status
                model.updated_by = context.principal_id
                await session.flush()
                result = _organization_record(model)
                self._fail("after_fact")
                await _append_change(
                    session,
                    context=context,
                    metadata=metadata,
                    object_type="organization",
                    record=result,
                    before=before,
                    organization_id=result.id,
                    workspace_id=None,
                )
                return result
        except StaleDataError as error:
            raise VersionConflict("organization version does not match") from error
        except IntegrityError as error:
            raise ResourceConflict("organization update conflicts with persisted facts") from error

    async def get_workspace(self, tenant_id: UUID, workspace_id: UUID) -> WorkspaceRecord | None:
        async with self._session_factory() as session:
            model = await session.scalar(
                select(Workspace).where(
                    Workspace.tenant_id == tenant_id,
                    Workspace.id == workspace_id,
                )
            )
            return _workspace_record(model) if model else None

    async def list_workspaces(self, tenant_id: UUID) -> tuple[WorkspaceRecord, ...]:
        async with self._session_factory() as session:
            models = (
                await session.scalars(
                    select(Workspace)
                    .where(Workspace.tenant_id == tenant_id)
                    .order_by(Workspace.business_key, Workspace.id)
                )
            ).all()
            return tuple(_workspace_record(model) for model in models)

    async def create_workspace(
        self,
        *,
        context: ActorContext,
        organization_id: UUID,
        business_key: str,
        name: str,
        metadata: MutationMetadata,
    ) -> WorkspaceRecord:
        try:
            async with self._session_factory() as session, session.begin():
                await _lock_idempotency(session, context, metadata)
                replay = await _replay(session, context, metadata, "workspace")
                if replay is not None:
                    return _workspace_from_payload(replay)
                model = Workspace(
                    id=uuid4(),
                    tenant_id=context.tenant_id,
                    organization_id=organization_id,
                    business_key=business_key,
                    name=name,
                    status="active",
                    version=1,
                    created_by=context.principal_id,
                    updated_by=context.principal_id,
                )
                session.add(model)
                await session.flush()
                result = _workspace_record(model)
                self._fail("after_fact")
                await _append_change(
                    session,
                    context=context,
                    metadata=metadata,
                    object_type="workspace",
                    record=result,
                    before=None,
                    organization_id=result.organization_id,
                    workspace_id=result.id,
                )
                return result
        except IntegrityError as error:
            raise ResourceConflict("workspace conflicts with persisted facts") from error

    async def update_workspace(
        self,
        *,
        context: ActorContext,
        workspace_id: UUID,
        expected_version: int,
        name: str | None,
        status: str | None,
        metadata: MutationMetadata,
    ) -> WorkspaceRecord:
        try:
            async with self._session_factory() as session, session.begin():
                await _lock_idempotency(session, context, metadata)
                replay = await _replay(session, context, metadata, "workspace")
                if replay is not None:
                    return _workspace_from_payload(replay)
                model = await session.scalar(
                    select(Workspace)
                    .where(
                        Workspace.tenant_id == context.tenant_id,
                        Workspace.id == workspace_id,
                    )
                    .with_for_update()
                )
                if model is None:
                    raise ResourceNotFound("workspace not found")
                if model.version != expected_version:
                    raise VersionConflict("workspace version does not match")
                before = _workspace_payload(_workspace_record(model))
                if name is not None:
                    model.name = name
                if status is not None:
                    model.status = status
                model.updated_by = context.principal_id
                await session.flush()
                result = _workspace_record(model)
                self._fail("after_fact")
                await _append_change(
                    session,
                    context=context,
                    metadata=metadata,
                    object_type="workspace",
                    record=result,
                    before=before,
                    organization_id=result.organization_id,
                    workspace_id=result.id,
                )
                return result
        except StaleDataError as error:
            raise VersionConflict("workspace version does not match") from error
        except IntegrityError as error:
            raise ResourceConflict("workspace update conflicts with persisted facts") from error

    def _fail(self, stage: str) -> None:
        if self._failure_injector:
            self._failure_injector(stage)


async def _replay(
    session: AsyncSession,
    context: ActorContext,
    metadata: MutationMetadata,
    object_type: str,
) -> dict[str, object] | None:
    event = await session.scalar(
        select(OutboxEvent).where(
            OutboxEvent.tenant_id == context.tenant_id,
            OutboxEvent.idempotency_key == metadata.idempotency_key,
        )
    )
    if event is None:
        return None
    if (
        event.aggregate_type != object_type
        or event.payload.get("request_digest") != metadata.request_digest
    ):
        raise IdempotencyConflict("Idempotency-Key was already used for another request")
    result = event.payload.get("result")
    if not isinstance(result, dict):
        raise IdempotencyConflict("persisted idempotency result is invalid")
    return cast(dict[str, object], result)


async def _lock_idempotency(
    session: AsyncSession,
    context: ActorContext,
    metadata: MutationMetadata,
) -> None:
    """Serialize retries for one tenant-bound key until the transaction commits."""

    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"{context.tenant_id}:{metadata.idempotency_key}"},
    )


async def _append_change(
    session: AsyncSession,
    *,
    context: ActorContext,
    metadata: MutationMetadata,
    object_type: str,
    record: TenantRecord | OrganizationRecord | WorkspaceRecord,
    before: dict[str, object] | None,
    organization_id: UUID | None,
    workspace_id: UUID | None,
) -> None:
    now = datetime.now(UTC)
    result = _record_payload(record)
    session.add(
        AuditEvent(
            id=uuid4(),
            tenant_id=context.tenant_id,
            actor_id=context.principal_id,
            actor_type=context.actor_type.value,
            action=metadata.action,
            object_type=object_type,
            object_id=record.id,
            before_summary=before,
            after_summary=result,
            reason=None,
            result="success",
            policy_versions=list(metadata.policy_versions),
            schema_version=1,
            correlation_id=context.correlation_id,
            trace_id=context.trace_id,
            occurred_at=now,
        )
    )
    session.add(
        OutboxEvent(
            event_id=uuid4(),
            event_type=f"gridcrew.{metadata.action.replace(':', '.')}.v1",
            schema_version=1,
            tenant_id=context.tenant_id,
            organization_id=organization_id,
            workspace_id=workspace_id,
            actor_id=context.principal_id,
            actor_type=context.actor_type.value,
            occurred_at=now,
            producer="gridcrew-api",
            correlation_id=context.correlation_id,
            causation_id=None,
            trace_id=context.trace_id,
            idempotency_key=metadata.idempotency_key,
            aggregate_type=object_type,
            aggregate_id=record.id,
            aggregate_version=record.version,
            payload={
                "aggregate_id": str(record.id),
                "aggregate_version": record.version,
                "request_digest": metadata.request_digest,
                "result": result,
            },
            status="pending",
            attempt_count=0,
            available_at=now,
            lease_owner=None,
            lease_expires_at=None,
            last_error_code=None,
        )
    )


def _tenant_record(model: Tenant) -> TenantRecord:
    return TenantRecord(
        id=model.id,
        business_key=model.business_key,
        name=model.name,
        status=model.status,
        version=model.version,
    )


def _organization_record(model: Organization) -> OrganizationRecord:
    return OrganizationRecord(
        id=model.id,
        tenant_id=model.tenant_id,
        business_key=model.business_key,
        name=model.name,
        parent_id=model.parent_id,
        status=model.status,
        version=model.version,
    )


def _workspace_record(model: Workspace) -> WorkspaceRecord:
    return WorkspaceRecord(
        id=model.id,
        tenant_id=model.tenant_id,
        organization_id=model.organization_id,
        business_key=model.business_key,
        name=model.name,
        status=model.status,
        version=model.version,
    )


def _record_payload(
    record: TenantRecord | OrganizationRecord | WorkspaceRecord,
) -> dict[str, object]:
    if isinstance(record, TenantRecord):
        return _tenant_payload(record)
    if isinstance(record, OrganizationRecord):
        return _organization_payload(record)
    return _workspace_payload(record)


def _tenant_payload(record: TenantRecord) -> dict[str, object]:
    return {
        "id": str(record.id),
        "business_key": record.business_key,
        "name": record.name,
        "status": record.status,
        "version": record.version,
    }


def _organization_payload(record: OrganizationRecord) -> dict[str, object]:
    return {
        "id": str(record.id),
        "tenant_id": str(record.tenant_id),
        "business_key": record.business_key,
        "name": record.name,
        "parent_id": str(record.parent_id) if record.parent_id else None,
        "status": record.status,
        "version": record.version,
    }


def _workspace_payload(record: WorkspaceRecord) -> dict[str, object]:
    return {
        "id": str(record.id),
        "tenant_id": str(record.tenant_id),
        "organization_id": str(record.organization_id),
        "business_key": record.business_key,
        "name": record.name,
        "status": record.status,
        "version": record.version,
    }


def _tenant_from_payload(payload: dict[str, object]) -> TenantRecord:
    return TenantRecord(
        id=UUID(str(payload["id"])),
        business_key=str(payload["business_key"]),
        name=str(payload["name"]),
        status=str(payload["status"]),
        version=int(cast(int, payload["version"])),
    )


def _organization_from_payload(payload: dict[str, object]) -> OrganizationRecord:
    parent = payload.get("parent_id")
    return OrganizationRecord(
        id=UUID(str(payload["id"])),
        tenant_id=UUID(str(payload["tenant_id"])),
        business_key=str(payload["business_key"]),
        name=str(payload["name"]),
        parent_id=UUID(str(parent)) if parent else None,
        status=str(payload["status"]),
        version=int(cast(int, payload["version"])),
    )


def _workspace_from_payload(payload: dict[str, object]) -> WorkspaceRecord:
    return WorkspaceRecord(
        id=UUID(str(payload["id"])),
        tenant_id=UUID(str(payload["tenant_id"])),
        organization_id=UUID(str(payload["organization_id"])),
        business_key=str(payload["business_key"]),
        name=str(payload["name"]),
        status=str(payload["status"]),
        version=int(cast(int, payload["version"])),
    )
