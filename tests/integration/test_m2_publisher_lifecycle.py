"""Real publisher entry point, physical signals/locks and unchanged accepted Tasks."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import signal
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, cast
from uuid import UUID, uuid4

import httpx
import pytest
from alembic import command
from alembic.config import Config
from gridcrew_api import create_app
from gridcrew_api.runtime import ApiRuntime, InfrastructureRuntime
from gridcrew_application import AuthorizationSubject
from gridcrew_config import Environment, Settings
from gridcrew_object_store import S3ObjectStore
from gridcrew_observability import parse_gridcrew_metrics
from gridcrew_persistence import SqlBasicProjectionConsumer
from gridcrew_persistence.models import (
    ActivityOperation,
    ExecutionProjection,
    TaskDeliverable,
    WorkflowExecutionChain,
    WorkflowExecutionRun,
)
from pydantic import SecretStr
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from tests.integration.m2_execution_observation import owned_empty_observation_database
from tests.integration.test_m2_task_delivery import (
    INPUT_BYTES,
    ROOT,
    _real_oidc_subject,
    _seed_task_source,
)
from tests.integration.test_m2_worker_health import OwnedProcess, _environment


async def _start(application_url: str) -> OwnedProcess:
    environment = _environment("agent", "unused-publisher-no-temporal-client", 0)
    environment.update(
        GRIDCREW_SERVICE_NAME="gridcrew-event-publisher",
        GRIDCREW_DATABASE_URL=application_url,
        GRIDCREW_EVENT_PUBLISHER_BATCH_SIZE="1",
        GRIDCREW_EVENT_PUBLISHER_LEASE_SECONDS="2",
        GRIDCREW_EVENT_PUBLISHER_POLL_INTERVAL_SECONDS="0.1",
    )
    # The publisher has no Worker health server; do not give Settings an invalid
    # zero port just because this test's process handle does not use HTTP health.
    environment.pop("GRIDCREW_WORKER_HEALTH_PORT")
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        "from gridcrew_event_publisher.main import run; run()",
        cwd=ROOT,
        env=environment,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    owned = OwnedProcess("event-publisher", process, 0)
    owned.reader = asyncio.create_task(owned.read_output())
    return owned


async def _event(engine: AsyncEngine, event: UUID) -> dict[str, Any]:
    async with engine.connect() as connection:
        row = (
            (
                await connection.execute(
                    text(
                        "SELECT status,attempt_count,lease_owner,lease_expires_at, "
                        "(SELECT count(*) FROM inbox_receipts i WHERE i.event_id=e.event_id "
                        "AND i.tenant_id=e.tenant_id AND i.consumer_name=:consumer) "
                        "AS inbox_count, "
                        "CAST(to_jsonb(e)-ARRAY['status','attempt_count','available_at',"
                        "'lease_owner','lease_expires_at','last_error_code'] AS text) AS immutable "
                        "FROM outbox_events e WHERE e.event_id=:event"
                    ),
                    {"event": event, "consumer": SqlBasicProjectionConsumer.name},
                )
            )
            .mappings()
            .one()
        )
    return {
        **{key: row[key] for key in row if key != "immutable"},
        "immutable_sha256": hashlib.sha256(row["immutable"].encode()).hexdigest(),
    }


async def _wait_event(
    engine: AsyncEngine, event: UUID, status: str, inbox: int, owned: OwnedProcess | None = None
) -> dict[str, Any]:
    async with asyncio.timeout(15):
        while True:
            if owned is not None and owned.process.returncode is not None:
                raise AssertionError(
                    f"Owned publisher exited {owned.process.returncode} before {status}/{inbox}"
                )
            row = await _event(engine, event)
            if row["status"] == status and row["inbox_count"] == inbox:
                return row
            await asyncio.sleep(0.05)


async def _wait_lock(engine: AsyncEngine, lock_type: str, blocker_pid: int) -> None:
    async with asyncio.timeout(15):
        while True:
            async with engine.connect() as connection:
                waiting = await connection.scalar(
                    text(
                        "SELECT EXISTS(SELECT 1 FROM pg_locks l "
                        "JOIN pg_stat_activity a ON a.pid=l.pid "
                        "WHERE a.datname=current_database() AND a.usename='gridcrew' "
                        "AND NOT l.granted AND l.locktype=:lock_type "
                        "AND :blocker=ANY(pg_blocking_pids(a.pid)))"
                    ),
                    {"lock_type": lock_type, "blocker": blocker_pid},
                )
            if waiting:
                return
            await asyncio.sleep(0.05)


async def _facts(engine: AsyncEngine, tasks: list[UUID]) -> dict[str, Any]:
    async with engine.connect() as connection:
        rows = (
            (
                await connection.execute(
                    text(
                        "SELECT CAST(to_jsonb(t) AS text) FROM tasks t "
                        "WHERE id=ANY(:tasks) ORDER BY id"
                    ),
                    {"tasks": tasks},
                )
            )
            .scalars()
            .all()
        )
        counts = {}
        for model in (
            WorkflowExecutionChain,
            WorkflowExecutionRun,
            ExecutionProjection,
            ActivityOperation,
            TaskDeliverable,
        ):
            counts[model.__tablename__] = int(
                await connection.scalar(select(func.count()).select_from(model)) or 0
            )
        dispatch = (
            await connection.execute(
                text(
                    "SELECT status,attempt_count FROM temporal_dispatch_records ORDER BY target_id"
                )
            )
        ).all()
    assert len(rows) == len(tasks)
    assert set(counts.values()) == {0}
    assert len(dispatch) == len(tasks) and all(tuple(row) == ("pending", 0) for row in dispatch)
    return {
        "task_facts_sha256": hashlib.sha256("\n".join(rows).encode()).hexdigest(),
        "execution_counts": counts,
        "unclaimed_start_transports": len(dispatch),
    }


@asynccontextmanager
async def _accepted_tasks(
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[
    tuple[str, str, InfrastructureRuntime, AsyncEngine, AuthorizationSubject, dict[str, UUID], str]
]:
    for name in (
        "GRIDCREW_TEST_OTLP_ENDPOINT",
        "GRIDCREW_TEST_OTEL_METRICS_URL",
        "GRIDCREW_TEST_APP_DATABASE_URL",
        "GRIDCREW_TEST_S3_ENDPOINT",
        "GRIDCREW_TEST_S3_ACCESS_KEY",
        "GRIDCREW_TEST_S3_SECRET_KEY",
    ):
        if not os.environ.get(name):
            pytest.fail(f"Physical publisher gate requires actual {name}; not skipped")
    database, migration_url, application_url = await owned_empty_observation_database(
        "gridcrew_test_s6_publisher"
    )
    monkeypatch.setenv("GRIDCREW_DATABASE_URL", migration_url)
    await asyncio.to_thread(command.upgrade, Config(ROOT / "migrations/alembic.ini"), "head")
    migration_engine = create_async_engine(migration_url)
    settings = Settings(
        env=Environment.TEST,
        database_url=SecretStr(application_url),
        s3_endpoint=os.environ["GRIDCREW_TEST_S3_ENDPOINT"],
        s3_access_key=SecretStr(os.environ["GRIDCREW_TEST_S3_ACCESS_KEY"]),
        s3_secret_key=SecretStr(os.environ["GRIDCREW_TEST_S3_SECRET_KEY"]),
        s3_bucket="gridcrew-m2-s5-test",
        otel_exporter_otlp_endpoint=os.environ["GRIDCREW_TEST_OTLP_ENDPOINT"],
        otel_prometheus_metrics_url=os.environ["GRIDCREW_TEST_OTEL_METRICS_URL"],
    )
    try:
        ids, checksum = await _seed_task_source(migration_engine)
        storage = S3ObjectStore(settings)
        await asyncio.to_thread(storage.ensure_bucket)
        await asyncio.to_thread(
            storage.put_bytes,
            f"test/tenants/{ids['tenant']}/artifacts/{ids['artifact']}/1.txt",
            INPUT_BYTES,
            media_type="text/plain",
            checksum=checksum,
        )
        runtime = InfrastructureRuntime(settings)
        app = create_app(settings, runtime_override=cast(ApiRuntime, runtime))
        async with app.router.lifespan_context(app):
            subject = await _real_oidc_subject(migration_engine, runtime.engine, settings, ids)
            yield database, application_url, runtime, migration_engine, subject, ids, checksum
    finally:
        await migration_engine.dispose()


async def _accept(
    runtime: InfrastructureRuntime,
    subject: AuthorizationSubject,
    ids: dict[str, UUID],
    checksum: str,
) -> tuple[UUID, UUID]:
    task = await runtime.tasks.create_task(
        subject,
        business_key="s6-physical-publisher-" + uuid4().hex,
        workspace_id=ids["workspace"],
        employee_release_id=ids["release"],
        goal="Verify physical technical delivery without executing this accepted Task",
        risk_level="low",
        artifact_id=ids["artifact"],
        artifact_version=1,
        expected_checksum=checksum,
        require_approval=False,
        reason="Owned S6 publisher lifecycle gate",
        idempotency_key=uuid4().hex,
    )
    async with runtime.engine.connect() as connection:
        event = (
            await connection.execute(
                text(
                    "SELECT event_id FROM outbox_events WHERE tenant_id=:tenant "
                    "AND aggregate_id=:task"
                ),
                {"tenant": ids["tenant"], "task": task.id},
            )
        ).scalar_one()
    return task.id, event


async def _instances() -> set[str]:
    async with httpx.AsyncClient(timeout=3, trust_env=False) as client:
        response = await client.get(os.environ["GRIDCREW_TEST_OTEL_METRICS_URL"])
        response.raise_for_status()
        assert len(response.content) <= 1024 * 1024
        return {
            match.group(1)
            for line in response.text.splitlines()
            if 'job="gridcrew-event-publisher"' in line
            and (match := re.search(r'instance="([0-9a-f-]{36})"', line))
        }


async def _delivered_metric(previous: set[str]) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=3, trust_env=False) as client, asyncio.timeout(20):
        while True:
            current = await _instances()
            added = current - previous
            assert len(added) <= 1
            if added:
                instance = next(iter(added))
                response = await client.get(os.environ["GRIDCREW_TEST_OTEL_METRICS_URL"])
                response.raise_for_status()
                assert len(response.content) <= 1024 * 1024
                lines = "\n".join(
                    line
                    for line in response.text.splitlines()
                    if f'instance="{instance}"' in line and 'job="gridcrew-event-publisher"' in line
                )
                samples = parse_gridcrew_metrics(lines)
                points = [
                    sample
                    for sample in samples
                    if sample.name.startswith("gridcrew_events_delivery_outcomes_")
                    and sample.labels == {"outcome": "delivered"}
                    and sample.value == 1
                ]
                if points:
                    assert "protected-body-marker" not in lines
                    assert all(
                        key not in lines
                        for key in ("task_id=", "tenant_id=", "run_id=", "command_id=")
                    )
                    return {"instance_id": instance, "sample": points[0].name, "delivered": 1}
            await asyncio.sleep(0.1)


@pytest.mark.integration
@pytest.mark.parametrize(
    "crash_after_inbox", [False, True], ids=["sigterm-drain", "sigkill-restart"]
)
async def test_physical_publisher_drain_or_restart_keeps_inbox_and_task_facts(
    monkeypatch: pytest.MonkeyPatch, crash_after_inbox: bool
) -> None:
    async with _accepted_tasks(monkeypatch) as scope:
        database, application_url, runtime, engine, subject, ids, checksum = scope
        task, event = await _accept(runtime, subject, ids, checksum)
        original = await _event(engine, event)
        assert original["status"] == "pending" and original["attempt_count"] == 0
        original_facts = await _facts(engine, [task])
        previous_instances = await _instances()
        publisher = None
        restarted = None
        second_task = second_event = None
        async with engine.connect() as consumer_lock, engine.connect() as acknowledgement_lock:
            consumer_pid = int(await consumer_lock.scalar(text("SELECT pg_backend_pid()")))
            acknowledgement_pid = int(
                await acknowledgement_lock.scalar(text("SELECT pg_backend_pid()"))
            )
            await consumer_lock.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": f"{ids['tenant']}:{SqlBasicProjectionConsumer.name}:{event}"},
            )
            try:
                publisher = await _start(application_url)
                await _wait_event(engine, event, "leased", 0, publisher)
                await _wait_lock(engine, "advisory", consumer_pid)
                if crash_after_inbox:
                    # Hold the ACK's actual UPDATE, not a fabricated consumer or
                    # hook. This connection does not change the event row.
                    await acknowledgement_lock.execute(
                        text(
                            "SELECT event_id FROM outbox_events WHERE event_id=:event "
                            "FOR NO KEY UPDATE"
                        ),
                        {"event": event},
                    )
                    await consumer_lock.rollback()
                    await _wait_event(engine, event, "leased", 1)
                    await _wait_lock(engine, "transactionid", acknowledgement_pid)
                    publisher.process.kill()  # Only this owned child, intentional physical crash.
                    await asyncio.wait_for(publisher.process.wait(), 10)
                    assert publisher.process.returncode == -signal.SIGKILL
                    await acknowledgement_lock.rollback()
                    # Keep the real lease timestamp and natural expiry. The
                    # restart reclaims with the product's unmodified claim path.
                    restarted = await _start(application_url)
                    await _wait_event(engine, event, "delivered", 1, restarted)
                    await restarted.stop()
                    assert restarted.process.returncode == 0
                else:
                    second_task, second_event = await _accept(runtime, subject, ids, checksum)
                    original_facts = await _facts(engine, [task, second_task])
                    publisher.process.terminate()
                    await asyncio.sleep(0.2)
                    assert publisher.process.returncode is None
                    assert (await _event(engine, event))["inbox_count"] == 0
                    await consumer_lock.rollback()
                    returncode = await asyncio.wait_for(publisher.process.wait(), 15)
                    assert returncode == 0
                    await _wait_event(engine, event, "delivered", 1)
                    second = await _event(engine, second_event)
                    assert (second["status"], second["attempt_count"], second["inbox_count"]) == (
                        "pending",
                        0,
                        0,
                    )
                after = await _event(engine, event)
                assert after["attempt_count"] == (2 if crash_after_inbox else 1)
                assert after["immutable_sha256"] == original["immutable_sha256"]
                assert after["lease_owner"] is after["lease_expires_at"] is None
                facts = await _facts(engine, [task] + ([second_task] if second_task else []))
                assert facts == original_facts
                async with engine.connect() as connection:
                    checkpoint = (
                        await connection.execute(
                            text(
                                "SELECT applied_version FROM projection_checkpoints "
                                "WHERE tenant_id=:tenant AND aggregate_id=:task "
                                "AND projector_name=:consumer AND aggregate_type='task'"
                            ),
                            {
                                "tenant": ids["tenant"],
                                "task": task,
                                "consumer": SqlBasicProjectionConsumer.name,
                            },
                        )
                    ).scalar_one()
                assert checkpoint == 1
                metric = await _delivered_metric(previous_instances)
                print(
                    "S6_PHYSICAL_PUBLISHER_EVIDENCE "
                    + json.dumps(
                        {
                            "database": database,
                            "task_id": str(task),
                            "event_id": str(event),
                            "second_task_id": str(second_task) if second_task else None,
                            "second_event_id": str(second_event) if second_event else None,
                            "mode": "sigkill-after-inbox-restart"
                            if crash_after_inbox
                            else "sigterm-drain",
                            "first_returncode": publisher.process.returncode,
                            "restart_returncode": restarted.process.returncode
                            if restarted
                            else None,
                            "delivery_status": after["status"],
                            "attempt_count": after["attempt_count"],
                            "inbox_count": after["inbox_count"],
                            "checkpoint_version": checkpoint,
                            "event_immutable_sha256": after["immutable_sha256"],
                            "facts": facts,
                            "current_process_metric": metric,
                            "second_event_untouched": not crash_after_inbox,
                            "business_task_executed": False,
                        },
                        sort_keys=True,
                    )
                )
            finally:
                await consumer_lock.rollback()
                await acknowledgement_lock.rollback()
                for owned in (publisher, restarted):
                    if owned is not None:
                        await owned.stop()
                        output = owned.output.decode()
                        assert application_url not in output
                        password = make_url(application_url).password
                        assert password and password not in output
                        for name in ("GRIDCREW_TEST_S3_ACCESS_KEY", "GRIDCREW_TEST_S3_SECRET_KEY"):
                            assert os.environ[name] not in output
