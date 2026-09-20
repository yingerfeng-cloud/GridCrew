"""Tenant-scoped persistence for append-only audit reads."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from gridcrew_application.audit import AuditEventRecord
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from gridcrew_persistence.models import AuditEvent


class SqlAuditStore:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    @classmethod
    def from_engine(cls, engine: AsyncEngine) -> SqlAuditStore:
        return cls(async_sessionmaker(engine, expire_on_commit=False))

    async def list_events(
        self,
        tenant_id: UUID,
        *,
        actor_id: UUID | None,
        action: str | None,
        object_type: str | None,
        organization_id: UUID | None,
        workspace_id: UUID | None,
        occurred_from: datetime | None,
        occurred_to: datetime | None,
    ) -> tuple[AuditEventRecord, ...]:
        statement = select(AuditEvent).where(AuditEvent.tenant_id == tenant_id)
        if actor_id is not None:
            statement = statement.where(AuditEvent.actor_id == actor_id)
        if action is not None:
            statement = statement.where(AuditEvent.action == action)
        if object_type is not None:
            statement = statement.where(AuditEvent.object_type == object_type)
        if organization_id is not None:
            statement = statement.where(AuditEvent.organization_id == organization_id)
        if workspace_id is not None:
            statement = statement.where(AuditEvent.workspace_id == workspace_id)
        if occurred_from is not None:
            statement = statement.where(AuditEvent.occurred_at >= occurred_from)
        if occurred_to is not None:
            statement = statement.where(AuditEvent.occurred_at <= occurred_to)
        statement = statement.order_by(AuditEvent.occurred_at.desc(), AuditEvent.id.desc())
        async with self._session_factory() as session:
            models = (await session.scalars(statement)).all()
            return tuple(_record(model) for model in models)

    async def get_event(self, tenant_id: UUID, event_id: UUID) -> AuditEventRecord | None:
        async with self._session_factory() as session:
            model = await session.scalar(
                select(AuditEvent).where(
                    AuditEvent.tenant_id == tenant_id,
                    AuditEvent.id == event_id,
                )
            )
            return _record(model) if model else None


def _record(model: AuditEvent) -> AuditEventRecord:
    return AuditEventRecord(
        id=model.id,
        tenant_id=model.tenant_id,
        organization_id=model.organization_id,
        workspace_id=model.workspace_id,
        actor_id=model.actor_id,
        actor_type=model.actor_type,
        action=model.action,
        object_type=model.object_type,
        object_id=model.object_id,
        before_summary=model.before_summary,
        after_summary=model.after_summary,
        reason=model.reason,
        result=model.result,
        policy_versions=tuple(model.policy_versions),
        schema_version=model.schema_version,
        correlation_id=model.correlation_id,
        trace_id=model.trace_id,
        occurred_at=model.occurred_at,
    )
