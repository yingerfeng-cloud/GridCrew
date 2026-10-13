"""Transactional source metadata, operation identity, audit and Outbox adapter."""

from __future__ import annotations

from uuid import UUID

from gridcrew_application import (
    ActorContext,
    IdempotencyConflict,
    InvalidMutation,
    MutationMetadata,
)
from gridcrew_contracts.source_reads import SourceReadView
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from gridcrew_persistence.change_log import append_change, lock_idempotency
from gridcrew_persistence.source_read_models import ConnectorSourceRead


class SqlSourceReadStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    @classmethod
    def from_engine(cls, engine: AsyncEngine) -> SqlSourceReadStore:
        return cls(async_sessionmaker(engine, expire_on_commit=False))

    async def find_operation(self, tenant: UUID, actor: UUID, key: str) -> SourceReadView | None:
        async with self._sessions() as session:
            row = await session.scalar(
                select(ConnectorSourceRead).where(
                    ConnectorSourceRead.tenant_id == tenant,
                    ConnectorSourceRead.actor_id == actor,
                    ConnectorSourceRead.operation_key == key,
                )
            )
            return _view(row) if row is not None else None

    async def get(self, tenant: UUID, actor: UUID, identity: UUID) -> SourceReadView | None:
        async with self._sessions() as session:
            row = await session.scalar(
                select(ConnectorSourceRead).where(
                    ConnectorSourceRead.tenant_id == tenant,
                    ConnectorSourceRead.actor_id == actor,
                    ConnectorSourceRead.id == identity,
                )
            )
            return _view(row) if row is not None else None

    async def recent(
        self, tenant: UUID, actor: UUID, environment: UUID, limit: int
    ) -> tuple[SourceReadView, ...]:
        if not 1 <= limit <= 51:
            raise InvalidMutation("Source history window is outside its bound")
        async with self._sessions() as session:
            rows = await session.scalars(
                select(ConnectorSourceRead)
                .where(
                    ConnectorSourceRead.tenant_id == tenant,
                    ConnectorSourceRead.actor_id == actor,
                    ConnectorSourceRead.environment_id == environment,
                )
                .order_by(ConnectorSourceRead.observed_at.desc(), ConnectorSourceRead.id.desc())
                .limit(limit)
            )
            return tuple(_view(row) for row in rows)

    async def save(self, context: ActorContext, record: SourceReadView) -> SourceReadView:
        if context.tenant_id != record.tenant_id or context.principal_id != record.actor_id:
            raise InvalidMutation("Source observation belongs to another actor or tenant")
        metadata = MutationMetadata(
            action="connector:source_read",
            idempotency_key="source-read:"
            + payload_checksum(
                {
                    "actor": str(record.actor_id),
                    "operation_key": record.operation_key,
                }
            ),
            request_digest=record.request_checksum,
            policy_versions=context.policy_versions,
        )
        async with self._sessions() as session, session.begin():
            await lock_idempotency(session, context, metadata)
            existing = await session.scalar(
                select(ConnectorSourceRead).where(
                    ConnectorSourceRead.tenant_id == record.tenant_id,
                    ConnectorSourceRead.actor_id == record.actor_id,
                    ConnectorSourceRead.operation_key == record.operation_key,
                )
            )
            if existing is not None:
                original = _view(existing)
                if (
                    original.request_checksum != record.request_checksum
                    or original.response_checksum != record.response_checksum
                ):
                    raise IdempotencyConflict(
                        "Source operation was already observed with different request or receipt"
                    )
                return original
            session.add(
                ConnectorSourceRead(
                    id=record.id,
                    tenant_id=record.tenant_id,
                    actor_id=record.actor_id,
                    connector_id=record.connector.object_id,
                    connector_version=record.connector.version,
                    environment_id=record.environment.object_id,
                    environment_version=record.environment.version,
                    operation_key=record.operation_key,
                    request_checksum=record.request_checksum,
                    response_checksum=record.response_checksum,
                    observed_at=record.observed_at,
                    snapshot=record.model_dump(mode="json"),
                )
            )
            await append_change(
                session,
                context=context,
                metadata=metadata,
                object_type="connector_source_read",
                object_id=record.id,
                object_version=1,
                result=record.model_dump(mode="json"),
                before=None,
                organization_id=record.environment.scope.organization_id,
                workspace_id=record.environment.scope.workspace_id,
            )
            await session.flush()
            return record


def _view(row: ConnectorSourceRead) -> SourceReadView:
    record = SourceReadView.model_validate(row.snapshot)
    if (
        record.id,
        record.tenant_id,
        record.actor_id,
        record.environment.object_id,
        record.environment.version,
        record.connector.object_id,
        record.connector.version,
        record.operation_key,
        record.request_checksum,
        record.response_checksum,
        record.observed_at,
    ) != (
        row.id,
        row.tenant_id,
        row.actor_id,
        row.environment_id,
        row.environment_version,
        row.connector_id,
        row.connector_version,
        row.operation_key,
        row.request_checksum,
        row.response_checksum,
        row.observed_at,
    ):
        raise InvalidMutation("Stored source observation identity is invalid")
    return record
