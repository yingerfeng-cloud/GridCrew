"""Independent PostgreSQL Outbox publisher process."""

from __future__ import annotations

import asyncio
import socket
from datetime import timedelta
from time import perf_counter
from uuid import uuid4

from gridcrew_application import EventDeliveryService
from gridcrew_config import Settings, load_settings
from gridcrew_observability import configure_observability, get_logger
from gridcrew_observability.process import run_until_signal
from gridcrew_observability.runtime import ObservabilityRuntime
from gridcrew_persistence import (
    SqlBasicProjectionConsumer,
    SqlOutboxDeliveryStore,
    create_database_engine,
)
from sqlalchemy.ext.asyncio import AsyncEngine

from gridcrew_event_publisher.metrics import EventPublisherMetrics

logger = get_logger(__name__)


async def run_publisher(settings: Settings, *, stop: asyncio.Event | None = None) -> None:
    observability = configure_observability(settings)
    engine = None
    try:
        engine = create_database_engine(settings)
        await _run_publisher(settings, engine, observability, stop=stop)
    finally:
        try:
            if engine is not None:
                await engine.dispose()
        finally:
            observability.shutdown()


async def _run_publisher(
    settings: Settings,
    engine: AsyncEngine,
    observability: ObservabilityRuntime,
    *,
    stop: asyncio.Event | None = None,
) -> None:
    metrics = EventPublisherMetrics(observability.meter)
    store = SqlOutboxDeliveryStore.from_engine(engine)
    service = EventDeliveryService(
        store,
        [SqlBasicProjectionConsumer.from_engine(engine)],
        batch_size=settings.event_publisher_batch_size,
        lease_duration=timedelta(seconds=settings.event_publisher_lease_seconds),
        max_attempts=settings.event_publisher_max_attempts,
        base_backoff=timedelta(seconds=settings.event_publisher_base_backoff_seconds),
        max_backoff=timedelta(seconds=settings.event_publisher_max_backoff_seconds),
    )
    worker_id = f"{settings.service_name}:{socket.gethostname()}:{uuid4().hex}"
    stop_event = stop or asyncio.Event()
    logger.info("event_publisher_started")
    try:
        while not stop_event.is_set():
            started = perf_counter()
            try:
                with observability.tracer.start_as_current_span(
                    "gridcrew outbox delivery batch"
                ) as span:
                    result = await service.run_once(worker_id)
                    span.set_attribute("gridcrew.events.claimed", result.claimed)
                    span.set_attribute("gridcrew.events.delivered", result.delivered)
                    span.set_attribute("gridcrew.events.retried", result.retried)
                    span.set_attribute("gridcrew.events.quarantined", result.quarantined)
                duration_ms = (perf_counter() - started) * 1000
                metrics.record_run(result, duration_ms)
                metrics.record_backlog(await store.backlog())
                if result.claimed:
                    logger.info(
                        "event_delivery_batch_completed",
                        claimed=result.claimed,
                        delivered=result.delivered,
                        retried=result.retried,
                        quarantined=result.quarantined,
                    )
            except Exception:
                duration_ms = (perf_counter() - started) * 1000
                metrics.record_publisher_failure(duration_ms)
                logger.exception("event_delivery_batch_failed")
            try:
                await asyncio.wait_for(
                    stop_event.wait(),
                    timeout=settings.event_publisher_poll_interval_seconds,
                )
            except TimeoutError:
                pass
    finally:
        logger.info("event_publisher_stopped")


def run() -> None:
    settings = load_settings()
    asyncio.run(run_until_signal(lambda stop: run_publisher(settings, stop=stop)))
