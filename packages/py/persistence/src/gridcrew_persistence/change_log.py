"""Shared transactional idempotency, audit, and Outbox primitives."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import cast
from uuid import UUID, uuid4

from gridcrew_application import ActorContext, IdempotencyConflict, MutationMetadata
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.models import AuditEvent, OutboxEvent


async def lock_idempotency(
    session: AsyncSession,
    context: ActorContext,
    metadata: MutationMetadata,
) -> None:
    """Serialize retries for one tenant-bound key until the transaction commits."""

    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"{context.tenant_id}:{metadata.idempotency_key}"},
    )


async def replay_result(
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


async def append_change(
    session: AsyncSession,
    *,
    context: ActorContext,
    metadata: MutationMetadata,
    object_type: str,
    object_id: UUID,
    object_version: int,
    result: dict[str, object],
    before: dict[str, object] | None,
    organization_id: UUID | None,
    workspace_id: UUID | None,
) -> None:
    now = datetime.now(UTC)
    session.add(
        AuditEvent(
            id=uuid4(),
            tenant_id=context.tenant_id,
            organization_id=organization_id,
            workspace_id=workspace_id,
            actor_id=context.principal_id,
            actor_type=context.actor_type.value,
            action=metadata.action,
            object_type=object_type,
            object_id=object_id,
            before_summary=before,
            after_summary=result,
            reason=metadata.reason,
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
            aggregate_id=object_id,
            aggregate_version=object_version,
            payload={
                "aggregate_id": str(object_id),
                "aggregate_version": object_version,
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
