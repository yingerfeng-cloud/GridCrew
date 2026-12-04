"""Owned real Task facts survive publisher interruption after Inbox commit."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from uuid import UUID

import pytest
from gridcrew_application import EventDeliveryService, OutboxEventRecord
from gridcrew_persistence import SqlBasicProjectionConsumer, SqlOutboxDeliveryStore
from gridcrew_persistence.event_delivery import _record
from gridcrew_persistence.models import ExecutionProjection, InboxReceipt, OutboxEvent
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker


class _OwnedOutbox(SqlOutboxDeliveryStore):
    """Test selector only: never lease another test's event or alter its payload."""

    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], tenant: UUID, task: UUID
    ) -> None:
        super().__init__(sessions)
        self.tenant, self.task = tenant, task

    async def claim(
        self, *, worker_id: str, batch_size: int, now: datetime, lease_duration: timedelta
    ) -> tuple[OutboxEventRecord, ...]:
        async with self._session_factory() as session, session.begin():
            rows = list(
                (
                    await session.scalars(
                        select(OutboxEvent)
                        .where(
                            OutboxEvent.tenant_id == self.tenant,
                            OutboxEvent.aggregate_id == self.task,
                            or_(
                                and_(
                                    OutboxEvent.status == "pending", OutboxEvent.available_at <= now
                                ),
                                and_(
                                    OutboxEvent.status == "leased",
                                    OutboxEvent.lease_expires_at <= now,
                                ),
                            ),
                        )
                        .order_by(OutboxEvent.occurred_at, OutboxEvent.event_id)
                        .limit(batch_size)
                        .with_for_update(skip_locked=True)
                    )
                ).all()
            )
            for row in rows:
                row.status = "leased"
                row.attempt_count += 1
                row.lease_owner = worker_id
                row.lease_expires_at = now + lease_duration
            await session.flush()
            return tuple(_record(row) for row in rows)


async def verify_owned_task_outbox(engine: AsyncEngine, tenant: UUID, task: UUID) -> None:
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with sessions() as session:
        original = await session.get(ExecutionProjection, (tenant, task))
        assert original is not None and original.state == "cancelled"
        original_order = (
            original.run_id,
            original.run_generation,
            original.run_sequence,
            original.chain_sequence,
            original.state,
            original.source_event_id,
        )
        rows = list(
            (
                await session.scalars(
                    select(OutboxEvent).where(
                        OutboxEvent.tenant_id == tenant,
                        OutboxEvent.aggregate_id == task,
                    )
                )
            ).all()
        )
        assert len(rows) < 100 and all(row.status == "pending" for row in rows)
        assert {
            "gridcrew.task.result_delivered.v1",
            "gridcrew.task.result_abandoned.v1",
            "gridcrew.execution.projected.v1",
        } <= {row.event_type for row in rows}
        event_ids = {row.event_id for row in rows}
    interrupted_event: UUID | None = None

    def stop_after_inbox(event: OutboxEventRecord) -> None:
        nonlocal interrupted_event
        if interrupted_event is None:
            assert event.tenant_id == tenant and event.aggregate_id == task
            interrupted_event = event.event_id
            raise OSError("owned publisher interrupted after Inbox commit before Outbox ACK")

    consumer = SqlBasicProjectionConsumer.from_engine(engine)
    service = EventDeliveryService(
        _OwnedOutbox(sessions, tenant, task),
        [consumer],
        batch_size=100,
        lease_duration=timedelta(seconds=1),
        max_attempts=5,
        base_backoff=timedelta(seconds=1),
        max_backoff=timedelta(seconds=10),
        after_consume=stop_after_inbox,
    )
    with pytest.raises(OSError, match="after Inbox commit"):
        await service.run_once("s5-owned-publisher-first")
    assert interrupted_event is not None
    async with sessions() as session:
        assert (
            await session.scalar(
                select(func.count())
                .select_from(InboxReceipt)
                .where(
                    InboxReceipt.tenant_id == tenant,
                    InboxReceipt.consumer_name == consumer.name,
                    InboxReceipt.event_id == interrupted_event,
                )
            )
            == 1
        )
    await asyncio.sleep(1.1)  # expire only this technical lease; no Workflow business clock
    retry = await service.run_once("s5-owned-publisher-resumed")
    assert retry.delivered == len(event_ids) and retry.quarantined == retry.retried == 0
    async with sessions() as session:
        receipts = list(
            (
                await session.scalars(
                    select(InboxReceipt.event_id).where(
                        InboxReceipt.tenant_id == tenant,
                        InboxReceipt.consumer_name == consumer.name,
                        InboxReceipt.event_id.in_(event_ids),
                    )
                )
            ).all()
        )
        assert set(receipts) == event_ids and len(receipts) == len(event_ids)
        statuses = list(
            (
                await session.scalars(
                    select(OutboxEvent.status).where(
                        OutboxEvent.event_id.in_(event_ids),
                        OutboxEvent.tenant_id == tenant,
                    )
                )
            ).all()
        )
        assert statuses == ["delivered"] * len(event_ids)
        after = await session.get(ExecutionProjection, (tenant, task))
        assert after is not None
        assert (
            after.run_id,
            after.run_generation,
            after.run_sequence,
            after.chain_sequence,
            after.state,
            after.source_event_id,
        ) == original_order
        # The publisher's metadata checkpoint is not execution ordering or an engine.
        assert await consumer.consume(_record(rows[0])) == "duplicate"
