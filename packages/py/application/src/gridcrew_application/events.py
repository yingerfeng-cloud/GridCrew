"""M1 technical event delivery contracts and orchestration."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import UUID

from gridcrew_domain import ActorType

from gridcrew_application.authorization import ActorContext, AuthenticationMethod


@dataclass(frozen=True, slots=True)
class OutboxEventRecord:
    event_id: UUID
    event_type: str
    schema_version: int
    tenant_id: UUID
    organization_id: UUID | None
    workspace_id: UUID | None
    actor_id: UUID
    actor_type: str
    occurred_at: datetime
    producer: str
    correlation_id: str
    causation_id: str | None
    trace_id: str
    idempotency_key: str
    aggregate_type: str
    aggregate_id: UUID
    aggregate_version: int
    payload: dict[str, object]
    attempt_count: int


@dataclass(frozen=True, slots=True)
class DeliveryRunResult:
    claimed: int
    delivered: int
    retried: int
    quarantined: int


@dataclass(frozen=True, slots=True)
class OutboxBacklog:
    pending: int
    leased: int
    quarantined: int

    def __post_init__(self) -> None:
        if min(self.pending, self.leased, self.quarantined) < 0:
            raise ValueError("outbox backlog counts cannot be negative")


@dataclass(frozen=True, slots=True)
class OutboxReplayResult:
    event_id: UUID
    tenant_id: UUID
    previous_attempt_count: int
    previous_error_code: str | None
    replayed_at: datetime


class EventConsumerError(Exception):
    def __init__(self, error_code: str) -> None:
        super().__init__(error_code)
        self.error_code = error_code


class DeliveryLeaseLost(Exception):
    pass


class EventReplayDenied(Exception):
    pass


class EventReplayNotAvailable(Exception):
    pass


class OutboxDeliveryStore(Protocol):
    async def claim(
        self,
        *,
        worker_id: str,
        batch_size: int,
        now: datetime,
        lease_duration: timedelta,
    ) -> tuple[OutboxEventRecord, ...]: ...

    async def mark_delivered(self, *, event_id: UUID, worker_id: str) -> None: ...

    async def mark_failed(
        self,
        *,
        event_id: UUID,
        worker_id: str,
        error_code: str,
        now: datetime,
        max_attempts: int,
        base_backoff: timedelta,
        max_backoff: timedelta,
    ) -> str: ...

    async def backlog(self) -> OutboxBacklog: ...


class OutboxReplayStore(Protocol):
    async def load_maintenance_actor(
        self,
        *,
        tenant_id: UUID,
        principal_id: UUID,
        correlation_id: str,
        trace_id: str,
    ) -> ActorContext | None: ...

    async def replay_quarantined(
        self,
        *,
        context: ActorContext,
        event_id: UUID,
        reason: str,
        now: datetime,
    ) -> OutboxReplayResult: ...


class DurableEventConsumer(Protocol):
    @property
    def name(self) -> str: ...

    async def consume(self, event: OutboxEventRecord) -> str: ...


class EventDeliveryService:
    def __init__(
        self,
        store: OutboxDeliveryStore,
        consumers: Sequence[DurableEventConsumer],
        *,
        batch_size: int,
        lease_duration: timedelta,
        max_attempts: int,
        base_backoff: timedelta,
        max_backoff: timedelta,
        after_consume: Callable[[OutboxEventRecord], None] | None = None,
    ) -> None:
        if (
            not consumers
            or len({consumer.name for consumer in consumers}) != len(consumers)
            or batch_size < 1
            or batch_size > 100
            or lease_duration <= timedelta(0)
            or max_attempts < 1
            or base_backoff <= timedelta(0)
            or max_backoff < base_backoff
        ):
            raise ValueError("event delivery configuration is invalid")
        self._store = store
        self._consumers = tuple(consumers)
        self._batch_size = batch_size
        self._lease_duration = lease_duration
        self._max_attempts = max_attempts
        self._base_backoff = base_backoff
        self._max_backoff = max_backoff
        self._after_consume = after_consume

    async def run_once(self, worker_id: str, *, now: datetime | None = None) -> DeliveryRunResult:
        if not worker_id.strip() or len(worker_id) > 256:
            raise ValueError("worker_id is invalid")
        resolved_now = now or datetime.now(UTC)
        if resolved_now.utcoffset() is None:
            raise ValueError("event delivery time must include a timezone")
        events = await self._store.claim(
            worker_id=worker_id,
            batch_size=self._batch_size,
            now=resolved_now,
            lease_duration=self._lease_duration,
        )
        delivered = 0
        retried = 0
        quarantined = 0
        for event in events:
            try:
                for consumer in self._consumers:
                    await consumer.consume(event)
            except EventConsumerError as error:
                status = await self._fail(event, worker_id, error.error_code, resolved_now)
                retried += status == "pending"
                quarantined += status == "quarantined"
                continue
            except Exception:
                status = await self._fail(event, worker_id, "consumer_error", resolved_now)
                retried += status == "pending"
                quarantined += status == "quarantined"
                continue
            if self._after_consume is not None:
                self._after_consume(event)
            await self._store.mark_delivered(event_id=event.event_id, worker_id=worker_id)
            delivered += 1
        return DeliveryRunResult(
            claimed=len(events),
            delivered=delivered,
            retried=retried,
            quarantined=quarantined,
        )

    async def _fail(
        self, event: OutboxEventRecord, worker_id: str, error_code: str, now: datetime
    ) -> str:
        normalized = _error_code(error_code)
        return await self._store.mark_failed(
            event_id=event.event_id,
            worker_id=worker_id,
            error_code=normalized,
            now=now,
            max_attempts=self._max_attempts,
            base_backoff=self._base_backoff,
            max_backoff=self._max_backoff,
        )


class EventReplayService:
    """Controlled maintenance path; no public API or event payload mutation."""

    def __init__(self, store: OutboxReplayStore) -> None:
        self._store = store

    async def replay(
        self,
        *,
        tenant_id: UUID,
        principal_id: UUID,
        event_id: UUID,
        reason: str,
        correlation_id: str,
        trace_id: str,
        now: datetime | None = None,
    ) -> OutboxReplayResult:
        normalized_reason = reason.strip()
        if not normalized_reason or len(normalized_reason) > 2000:
            raise ValueError("event replay requires a reason of at most 2000 characters")
        if not correlation_id.strip() or not trace_id.strip():
            raise ValueError("event replay requires correlation and trace IDs")
        resolved_now = now or datetime.now(UTC)
        if resolved_now.utcoffset() is None:
            raise ValueError("event replay time must include a timezone")
        context = await self._store.load_maintenance_actor(
            tenant_id=tenant_id,
            principal_id=principal_id,
            correlation_id=correlation_id,
            trace_id=trace_id,
        )
        if (
            context is None
            or context.authentication_method is not AuthenticationMethod.TRUSTED_SYSTEM
            or context.actor_type is not ActorType.HUMAN
        ):
            raise EventReplayDenied("active human tenant administrator is required")
        return await self._store.replay_quarantined(
            context=context,
            event_id=event_id,
            reason=normalized_reason,
            now=resolved_now,
        )


def _error_code(value: str) -> str:
    normalized = value.strip().lower().replace("-", "_")
    if (
        not normalized
        or len(normalized) > 128
        or any(character not in "abcdefghijklmnopqrstuvwxyz0123456789_" for character in normalized)
    ):
        return "consumer_error"
    return normalized
