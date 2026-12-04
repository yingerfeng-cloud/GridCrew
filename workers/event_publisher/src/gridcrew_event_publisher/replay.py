"""Controlled, tenant-bound command for replaying one quarantined event."""

from __future__ import annotations

import argparse
import asyncio
from uuid import UUID, uuid4

from gridcrew_application import EventReplayService
from gridcrew_config import load_settings
from gridcrew_observability import configure_observability, get_logger
from gridcrew_persistence import SqlOutboxReplayStore, create_database_engine

from gridcrew_event_publisher.metrics import EventPublisherMetrics

logger = get_logger(__name__)


def parser() -> argparse.ArgumentParser:
    value = argparse.ArgumentParser(
        description="Replay one quarantined GridCrew technical event with audit evidence."
    )
    value.add_argument("--tenant-id", type=UUID, required=True)
    value.add_argument("--principal-id", type=UUID, required=True)
    value.add_argument("--event-id", type=UUID, required=True)
    value.add_argument("--reason", required=True)
    return value


async def replay_event(*, tenant_id: UUID, principal_id: UUID, event_id: UUID, reason: str) -> None:
    settings = load_settings()
    observability = configure_observability(settings)
    metrics = EventPublisherMetrics(observability.meter)
    engine = create_database_engine(settings)
    operation_id = uuid4()
    try:
        result = await EventReplayService(SqlOutboxReplayStore.from_engine(engine)).replay(
            tenant_id=tenant_id,
            principal_id=principal_id,
            event_id=event_id,
            reason=reason,
            correlation_id=f"event-replay-{operation_id}",
            trace_id=operation_id.hex,
        )
        metrics.record_replay()
        logger.info(
            "event_replay_accepted",
            event_id=str(result.event_id),
            tenant_id=str(result.tenant_id),
            previous_attempt_count=result.previous_attempt_count,
        )
    finally:
        await engine.dispose()
        observability.shutdown()


def run() -> None:
    arguments = parser().parse_args()
    asyncio.run(
        replay_event(
            tenant_id=arguments.tenant_id,
            principal_id=arguments.principal_id,
            event_id=arguments.event_id,
            reason=arguments.reason,
        )
    )
