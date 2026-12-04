from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from gridcrew_application import EventDeliveryService, EventReplayDenied, EventReplayService
from gridcrew_persistence import (
    SqlBasicProjectionConsumer,
    SqlOutboxDeliveryStore,
    SqlOutboxReplayStore,
)
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

ROOT = Path(__file__).resolve().parents[2]


def database_urls() -> tuple[str, str]:
    migration_url = os.environ.get("GRIDCREW_TEST_DATABASE_URL")
    application_url = os.environ.get("GRIDCREW_TEST_APP_DATABASE_URL")
    if not migration_url or not application_url:
        pytest.skip("isolated migration and application database URLs are required")
    if not migration_url.rsplit("/", maxsplit=1)[-1].startswith("gridcrew_test"):
        pytest.fail("outbox integration refuses to alter a non-gridcrew_test database")
    if not application_url.rsplit("/", maxsplit=1)[-1].startswith("gridcrew_test"):
        pytest.fail("outbox integration requires a gridcrew_test application database")
    return migration_url, application_url


@dataclass(slots=True)
class EventDatabase:
    fixture_engine: AsyncEngine
    application_engine: AsyncEngine
    tenant_id: UUID
    actor_id: UUID
    replay_actor_id: UUID

    async def insert_event(
        self,
        *,
        aggregate_id: UUID,
        aggregate_version: int,
        aggregate_type: str = "organization",
        available_at: datetime,
    ) -> UUID:
        event_id = uuid4()
        async with self.fixture_engine.begin() as connection:
            await connection.execute(
                text(
                    "INSERT INTO outbox_events "
                    "(event_id, event_type, schema_version, tenant_id, organization_id, "
                    "workspace_id, actor_id, actor_type, occurred_at, producer, correlation_id, "
                    "causation_id, trace_id, idempotency_key, aggregate_type, aggregate_id, "
                    "aggregate_version, payload, status, attempt_count, available_at) VALUES "
                    "(:event_id, :event_type, 1, :tenant, NULL, NULL, :actor, 'system', :now, "
                    "'integration-fixture', :correlation, NULL, :trace, :idempotency, "
                    ":aggregate_type, :aggregate_id, :aggregate_version, "
                    "CAST(:payload AS jsonb), 'pending', 0, :available_at)"
                ),
                {
                    "event_id": event_id,
                    "event_type": f"gridcrew.{aggregate_type}.updated.v1",
                    "tenant": self.tenant_id,
                    "actor": self.actor_id,
                    "now": available_at,
                    "correlation": f"event-{event_id}",
                    "trace": event_id.hex,
                    "idempotency": f"event-{event_id}",
                    "aggregate_type": aggregate_type,
                    "aggregate_id": aggregate_id,
                    "aggregate_version": aggregate_version,
                    "payload": json.dumps(
                        {
                            "aggregate_id": str(aggregate_id),
                            "aggregate_version": aggregate_version,
                            "fixture": True,
                        }
                    ),
                    "available_at": available_at,
                },
            )
        return event_id


@pytest.fixture
async def event_database(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[EventDatabase]:
    migration_url, application_url = database_urls()
    monkeypatch.setenv("GRIDCREW_DATABASE_URL", migration_url)
    await asyncio.to_thread(command.downgrade, Config(ROOT / "migrations/alembic.ini"), "base")
    await asyncio.to_thread(command.upgrade, Config(ROOT / "migrations/alembic.ini"), "head")
    fixture_engine = create_async_engine(migration_url)
    application_engine = create_async_engine(application_url)
    system_id = uuid4()
    replay_actor_id = uuid4()
    replay_membership_id = uuid4()
    replay_role_id = uuid4()
    replay_assignment_id = uuid4()
    tenant_id = uuid4()
    async with fixture_engine.begin() as connection:
        await connection.execute(
            text(
                "INSERT INTO principals (id, actor_type, status, display_name, version) "
                "VALUES (:system, 'system', 'active', 'Event fixture', 1)"
            ),
            {"system": system_id},
        )
        await connection.execute(
            text(
                "INSERT INTO tenants "
                "(id, business_key, name, status, version, created_by, updated_by) VALUES "
                "(:tenant, :key, 'Event tenant', 'active', 1, :system, :system)"
            ),
            {"tenant": tenant_id, "key": f"events-{tenant_id}", "system": system_id},
        )
        await connection.execute(
            text(
                "INSERT INTO principals (id, actor_type, status, display_name, version) "
                "VALUES (:actor, 'human', 'active', 'Replay operator', 1)"
            ),
            {"actor": replay_actor_id},
        )
        await connection.execute(
            text(
                "INSERT INTO tenant_memberships "
                "(id, tenant_id, principal_id, status, version, created_by, updated_by) "
                "VALUES (:membership, :tenant, :actor, 'active', 1, :system, :system)"
            ),
            {
                "membership": replay_membership_id,
                "tenant": tenant_id,
                "actor": replay_actor_id,
                "system": system_id,
            },
        )
        await connection.execute(
            text(
                "INSERT INTO access_roles "
                "(id, tenant_id, business_key, name, status, version, created_by, updated_by) "
                "VALUES (:role, :tenant, 'tenant_admin', 'Tenant administrator', 'active', 1, "
                ":system, :system)"
            ),
            {"role": replay_role_id, "tenant": tenant_id, "system": system_id},
        )
        await connection.execute(
            text(
                "INSERT INTO role_assignments "
                "(id, tenant_id, principal_id, role_id, scope_type, organization_id, "
                "workspace_id, status, version, created_by, updated_by) VALUES "
                "(:assignment, :tenant, :actor, :role, 'tenant', NULL, NULL, 'active', 1, "
                ":system, :system)"
            ),
            {
                "assignment": replay_assignment_id,
                "tenant": tenant_id,
                "actor": replay_actor_id,
                "role": replay_role_id,
                "system": system_id,
            },
        )
    try:
        yield EventDatabase(
            fixture_engine,
            application_engine,
            tenant_id,
            system_id,
            replay_actor_id,
        )
    finally:
        await application_engine.dispose()
        await fixture_engine.dispose()


def delivery_service(
    database: EventDatabase,
    *,
    batch_size: int = 10,
    max_attempts: int = 3,
    after_consume: object | None = None,
) -> EventDeliveryService:
    callback = after_consume if callable(after_consume) else None
    return EventDeliveryService(
        SqlOutboxDeliveryStore.from_engine(database.application_engine),
        [SqlBasicProjectionConsumer.from_engine(database.application_engine)],
        batch_size=batch_size,
        lease_duration=timedelta(seconds=5),
        max_attempts=max_attempts,
        base_backoff=timedelta(seconds=1),
        max_backoff=timedelta(seconds=8),
        after_consume=callback,
    )


@pytest.mark.integration
async def test_outbox_delivery_and_competing_claims_are_durable(
    event_database: EventDatabase,
) -> None:
    now = datetime.now(UTC)
    first_aggregate = uuid4()
    second_aggregate = uuid4()
    await event_database.insert_event(
        aggregate_id=first_aggregate, aggregate_version=1, available_at=now
    )
    await event_database.insert_event(
        aggregate_id=second_aggregate, aggregate_version=1, available_at=now
    )
    result = await delivery_service(event_database).run_once("publisher-a", now=now)
    assert (result.claimed, result.delivered, result.retried, result.quarantined) == (2, 2, 0, 0)

    async with event_database.fixture_engine.connect() as connection:
        assert (
            await connection.scalar(
                text("SELECT count(*) FROM outbox_events WHERE status = 'delivered'")
            )
            == 2
        )
        assert await connection.scalar(text("SELECT count(*) FROM inbox_receipts")) == 2
        checkpoints = (
            (
                await connection.execute(
                    text(
                        "SELECT aggregate_id, applied_version FROM projection_checkpoints "
                        "ORDER BY aggregate_id"
                    )
                )
            )
            .tuples()
            .all()
        )
        assert set(checkpoints) == {(first_aggregate, 1), (second_aggregate, 1)}

    competing_ids = {
        await event_database.insert_event(
            aggregate_id=uuid4(), aggregate_version=1, available_at=now
        )
        for _ in range(6)
    }
    first_store = SqlOutboxDeliveryStore.from_engine(event_database.application_engine)
    second_store = SqlOutboxDeliveryStore.from_engine(event_database.application_engine)
    first_claim, second_claim = await asyncio.gather(
        first_store.claim(
            worker_id="publisher-1",
            batch_size=3,
            now=now,
            lease_duration=timedelta(seconds=5),
        ),
        second_store.claim(
            worker_id="publisher-2",
            batch_size=3,
            now=now,
            lease_duration=timedelta(seconds=5),
        ),
    )
    first_ids = {event.event_id for event in first_claim}
    second_ids = {event.event_id for event in second_claim}
    assert not first_ids & second_ids
    assert first_ids | second_ids == competing_ids


@pytest.mark.integration
async def test_consumer_commit_before_ack_recovers_without_duplicate_effect(
    event_database: EventDatabase,
) -> None:
    now = datetime.now(UTC)
    aggregate_id = uuid4()
    event_id = await event_database.insert_event(
        aggregate_id=aggregate_id, aggregate_version=1, available_at=now
    )

    class SimulatedPublisherCrash(RuntimeError):
        pass

    def crash_after_consume(_: object) -> None:
        raise SimulatedPublisherCrash("publisher stopped before acknowledgement")

    with pytest.raises(SimulatedPublisherCrash):
        await delivery_service(event_database, after_consume=crash_after_consume).run_once(
            "crashing-publisher", now=now
        )

    async with event_database.fixture_engine.connect() as connection:
        row = (
            await connection.execute(
                text("SELECT status, attempt_count FROM outbox_events WHERE event_id = :event"),
                {"event": event_id},
            )
        ).one()
        assert tuple(row) == ("leased", 1)
        assert (
            await connection.scalar(
                text("SELECT count(*) FROM inbox_receipts WHERE event_id = :event"),
                {"event": event_id},
            )
            == 1
        )

    recovered = await delivery_service(event_database).run_once(
        "recovery-publisher", now=now + timedelta(seconds=6)
    )
    assert (recovered.claimed, recovered.delivered) == (1, 1)
    async with event_database.fixture_engine.connect() as connection:
        row = (
            await connection.execute(
                text("SELECT status, attempt_count FROM outbox_events WHERE event_id = :event"),
                {"event": event_id},
            )
        ).one()
        assert tuple(row) == ("delivered", 2)
        assert (
            await connection.scalar(
                text("SELECT count(*) FROM inbox_receipts WHERE event_id = :event"),
                {"event": event_id},
            )
            == 1
        )
        assert (
            await connection.scalar(
                text(
                    "SELECT applied_version FROM projection_checkpoints "
                    "WHERE tenant_id = :tenant AND aggregate_id = :aggregate"
                ),
                {"tenant": event_database.tenant_id, "aggregate": aggregate_id},
            )
            == 1
        )


@pytest.mark.integration
async def test_projection_rejects_stale_versions_and_poison_events_quarantine(
    event_database: EventDatabase,
) -> None:
    now = datetime.now(UTC)
    aggregate_id = uuid4()
    version_two = await event_database.insert_event(
        aggregate_id=aggregate_id,
        aggregate_version=2,
        available_at=now - timedelta(seconds=1),
    )
    version_one = await event_database.insert_event(
        aggregate_id=aggregate_id, aggregate_version=1, available_at=now
    )
    delivered = await delivery_service(event_database).run_once("ordering-publisher", now=now)
    assert delivered.delivered == 2
    async with event_database.fixture_engine.connect() as connection:
        assert (
            await connection.scalar(
                text(
                    "SELECT applied_version FROM projection_checkpoints "
                    "WHERE tenant_id = :tenant AND aggregate_id = :aggregate"
                ),
                {"tenant": event_database.tenant_id, "aggregate": aggregate_id},
            )
            == 2
        )
        receipt_results = dict(
            (
                await connection.execute(
                    text(
                        "SELECT event_id, result FROM inbox_receipts "
                        "WHERE event_id IN (:version_one, :version_two)"
                    ),
                    {"version_one": version_one, "version_two": version_two},
                )
            )
            .tuples()
            .all()
        )
        assert set(receipt_results.values()) == {"applied", "ignored_stale"}

    poison_aggregate_id = uuid4()
    poison_id = await event_database.insert_event(
        aggregate_id=poison_aggregate_id,
        aggregate_version=1,
        aggregate_type="unsupported_fixture",
        available_at=now,
    )
    service = delivery_service(event_database, max_attempts=2)
    first_failure = await service.run_once("poison-publisher", now=now)
    assert (first_failure.retried, first_failure.quarantined) == (1, 0)
    second_failure = await service.run_once("poison-publisher", now=now + timedelta(seconds=1))
    assert (second_failure.retried, second_failure.quarantined) == (0, 1)
    async with event_database.fixture_engine.connect() as connection:
        row = (
            await connection.execute(
                text(
                    "SELECT status, attempt_count, last_error_code, payload FROM outbox_events "
                    "WHERE event_id = :event"
                ),
                {"event": poison_id},
            )
        ).one()
        assert row.status == "quarantined"
        assert row.attempt_count == 2
        assert row.last_error_code == "unsupported_aggregate"
        assert row.payload["fixture"] is True
        assert (
            await connection.scalar(
                text("SELECT count(*) FROM inbox_receipts WHERE event_id = :event"),
                {"event": poison_id},
            )
            == 0
        )

    store = SqlOutboxDeliveryStore.from_engine(event_database.application_engine)
    backlog = await store.backlog()
    assert backlog.quarantined == 1

    replayed_at = now + timedelta(seconds=2)
    replay = await EventReplayService(
        SqlOutboxReplayStore.from_engine(event_database.application_engine)
    ).replay(
        tenant_id=event_database.tenant_id,
        principal_id=event_database.replay_actor_id,
        event_id=poison_id,
        reason="Consumer support was deployed and the event is ready for controlled replay",
        correlation_id="controlled-replay-1",
        trace_id="9" * 32,
        now=replayed_at,
    )
    assert replay.previous_attempt_count == 2
    assert replay.previous_error_code == "unsupported_aggregate"
    async with event_database.fixture_engine.connect() as connection:
        row = (
            await connection.execute(
                text(
                    "SELECT status, attempt_count, last_error_code, payload FROM outbox_events "
                    "WHERE event_id = :event"
                ),
                {"event": poison_id},
            )
        ).one()
        assert (row.status, row.attempt_count, row.last_error_code) == ("pending", 0, None)
        assert row.payload == {
            "aggregate_id": str(poison_aggregate_id),
            "aggregate_version": 1,
            "fixture": True,
        }
        audit = (
            await connection.execute(
                text(
                    "SELECT actor_id, action, object_type, object_id, reason, before_summary, "
                    "after_summary FROM audit_events WHERE object_id = :event"
                ),
                {"event": poison_id},
            )
        ).one()
        assert audit.actor_id == event_database.replay_actor_id
        assert (audit.action, audit.object_type, audit.object_id) == (
            "outbox:replay",
            "outbox_event",
            poison_id,
        )
        assert audit.before_summary == {
            "status": "quarantined",
            "attempt_count": 2,
            "error_code": "unsupported_aggregate",
        }
        assert audit.after_summary == {"status": "pending", "attempt_count": 0}

    async with event_database.fixture_engine.begin() as connection:
        await connection.execute(
            text(
                "UPDATE role_assignments SET status = 'disabled' "
                "WHERE tenant_id = :tenant AND principal_id = :principal"
            ),
            {
                "tenant": event_database.tenant_id,
                "principal": event_database.replay_actor_id,
            },
        )
    with pytest.raises(EventReplayDenied):
        await EventReplayService(
            SqlOutboxReplayStore.from_engine(event_database.application_engine)
        ).replay(
            tenant_id=event_database.tenant_id,
            principal_id=event_database.replay_actor_id,
            event_id=poison_id,
            reason="A tenant member without the administrator role cannot replay an event",
            correlation_id="controlled-replay-2",
            trace_id="8" * 32,
            now=replayed_at,
        )

    with pytest.raises(EventReplayDenied):
        await EventReplayService(
            SqlOutboxReplayStore.from_engine(event_database.application_engine)
        ).replay(
            tenant_id=event_database.tenant_id,
            principal_id=event_database.actor_id,
            event_id=poison_id,
            reason="System principals cannot impersonate a human maintenance operator",
            correlation_id="controlled-replay-3",
            trace_id="7" * 32,
            now=replayed_at,
        )
