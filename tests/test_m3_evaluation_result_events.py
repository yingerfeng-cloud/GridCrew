"""Actual generic consumer/delivery algorithms; SQL/lease ports are explicit doubles."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_application import EventConsumerError, EventDeliveryService
from gridcrew_application.events import OutboxDeliveryStore, OutboxEventRecord
from gridcrew_persistence.event_delivery import SqlBasicProjectionConsumer
from gridcrew_persistence.models import InboxReceipt, ProjectionCheckpoint
from sqlalchemy.dialects.postgresql.dml import Insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


class ProjectionPort:
    """In-memory SQL results, not PostgreSQL transaction/locking evidence."""

    def __init__(self) -> None:
        self.receipts: dict[tuple[Any, ...], InboxReceipt] = {}
        self.checkpoints: dict[tuple[Any, ...], ProjectionCheckpoint] = {}

    def __call__(self) -> "ProjectionPort":
        return self

    def begin(self) -> "ProjectionPort":
        return self

    async def __aenter__(self) -> "ProjectionPort":
        return self

    async def __aexit__(self, *_: object) -> None:
        pass

    async def execute(self, *_: object) -> None:
        pass

    async def scalar(self, query: Any) -> Any:
        p = query.compile().params
        if isinstance(query, Insert):
            key = tuple(
                p[k] for k in ("tenant_id", "projector_name", "aggregate_type", "aggregate_id")
            )
            if key in self.checkpoints:
                return None
            self.checkpoints[key] = ProjectionCheckpoint(**p)
            return p["aggregate_id"]
        entity = query.column_descriptions[0]["entity"]
        if entity is InboxReceipt:
            row = self.receipts.get(
                tuple(p[k + "_1"] for k in ("tenant_id", "consumer_name", "event_id"))
            )
            return None if row is None else row.event_id
        assert entity is ProjectionCheckpoint
        return self.checkpoints.get(
            tuple(
                p[k + "_1"]
                for k in ("tenant_id", "projector_name", "aggregate_type", "aggregate_id")
            )
        )

    def add(self, row: InboxReceipt) -> None:
        self.receipts[row.tenant_id, row.consumer_name, row.event_id] = row


def event() -> OutboxEventRecord:
    identity = uuid4()
    return OutboxEventRecord(
        event_id=uuid4(),
        event_type="gridcrew.evaluation.result_collect.v1",
        schema_version=1,
        tenant_id=uuid4(),
        organization_id=uuid4(),
        workspace_id=uuid4(),
        actor_id=uuid4(),
        actor_type="human",
        occurred_at=datetime.now(UTC),
        producer="gridcrew-api",
        correlation_id="software-result-event",
        causation_id=None,
        trace_id=uuid4().hex,
        idempotency_key=f"evaluation-result:{identity}",
        aggregate_type="evaluation_result",
        aggregate_id=identity,
        aggregate_version=1,
        payload={"aggregate_id": str(identity), "aggregate_version": 1},
        attempt_count=1,
    )


class DeliveryPort:
    def __init__(self, original: OutboxEventRecord) -> None:
        self.original, self.delivered = original, False

    async def claim(self, **_: object) -> tuple[OutboxEventRecord, ...]:
        return () if self.delivered else (self.original,)

    async def mark_delivered(self, **args: object) -> None:
        assert args["event_id"] == self.original.event_id
        self.delivered = True

    async def mark_failed(self, **_: object) -> str:
        raise AssertionError("An actual result event must not be retried as unknown")


@pytest.mark.parametrize(
    "kind", ["evaluation_result", "evaluation_run", "evaluation_journal_closing"]
)
async def test_result_event_uses_original_publisher_consumer_and_duplicate_protocol(
    kind: str,
) -> None:
    port = ProjectionPort()
    consumer = SqlBasicProjectionConsumer(cast(async_sessionmaker[AsyncSession], port))
    original = replace(event(), aggregate_type=kind)
    delivery = DeliveryPort(original)
    service = EventDeliveryService(
        cast(OutboxDeliveryStore, delivery),
        [consumer],
        batch_size=1,
        lease_duration=timedelta(seconds=30),
        max_attempts=3,
        base_backoff=timedelta(seconds=1),
        max_backoff=timedelta(seconds=10),
    )
    result = await service.run_once("software-publisher")
    assert (result.claimed, result.delivered, result.retried, result.quarantined) == (1, 1, 0, 0)
    assert await consumer.consume(original) == "duplicate"
    assert await consumer.consume(replace(original, event_id=uuid4())) == "ignored_stale"
    assert len(port.receipts) == 2 and len(port.checkpoints) == 1


async def test_result_event_checkpoint_is_tenant_scoped() -> None:
    port = ProjectionPort()
    consumer = SqlBasicProjectionConsumer(cast(async_sessionmaker[AsyncSession], port))
    original = event()
    assert await consumer.consume(original) == "applied"
    other = replace(original, tenant_id=uuid4())
    assert await consumer.consume(other) == "applied"
    assert len(port.receipts) == len(port.checkpoints) == 2


async def test_unknown_aggregate_is_still_rejected_before_database_io() -> None:
    port = ProjectionPort()
    consumer = SqlBasicProjectionConsumer(cast(async_sessionmaker[AsyncSession], port))
    with pytest.raises(EventConsumerError, match="unsupported_aggregate"):
        await consumer.consume(replace(event(), aggregate_type="unregistered-result-kind"))
    assert not port.receipts and not port.checkpoints
