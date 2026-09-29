"""Actual native identity collision, product quarantine and finite Collector alert."""

from __future__ import annotations

import asyncio
import json
import os
from datetime import timedelta
from typing import cast
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from google.protobuf.duration_pb2 import Duration
from gridcrew_api import create_app
from gridcrew_api.runtime import ApiRuntime, InfrastructureRuntime
from gridcrew_application import TemporalDispatchService, task_workflow_id
from gridcrew_config import Environment, Settings
from gridcrew_dispatcher.main import TemporalTaskClient
from gridcrew_dispatcher.observation import COMPONENTS, ExecutionMetrics, ExecutionObserver
from gridcrew_object_store import S3ObjectStore
from gridcrew_persistence import SqlTemporalDispatchStore
from gridcrew_persistence.observation import SqlExecutionObservationReader
from gridcrew_temporal_workflows import DATA_CONVERTER
from gridcrew_temporal_workflows.runtime_logging import safe_temporal_runtime
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio.api.enums.v1 import EventType
from temporalio.api.workflowservice.v1 import RegisterNamespaceRequest
from temporalio.client import Client

from tests.integration.m2_execution_observation import (
    export_snapshot,
    owned_empty_observation_database,
    point_value,
    read_snapshot,
)
from tests.integration.test_m2_task_delivery import (
    INPUT_BYTES,
    ROOT,
    _real_oidc_subject,
    _seed_task_source,
)


@pytest.mark.integration
async def test_real_identity_conflict_is_quarantined_without_claiming_a_task_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in (
        "GRIDCREW_TEST_OTLP_ENDPOINT",
        "GRIDCREW_TEST_OTEL_METRICS_URL",
        "GRIDCREW_TEST_TEMPORAL_ADDRESS",
        "GRIDCREW_TEST_S3_ENDPOINT",
        "GRIDCREW_TEST_S3_ACCESS_KEY",
        "GRIDCREW_TEST_S3_SECRET_KEY",
    ):
        if not os.environ.get(name):
            pytest.fail(f"Quarantine gate requires actual {name}; not skipped")
    database, migration_url, application_url = await owned_empty_observation_database(
        "gridcrew_test_s6_quarantine"
    )
    monkeypatch.setenv("GRIDCREW_DATABASE_URL", migration_url)
    await asyncio.to_thread(command.upgrade, Config(ROOT / "migrations/alembic.ini"), "head")
    migration_engine = create_async_engine(migration_url)
    namespace = "s6-quarantine-" + uuid4().hex
    client = await Client.connect(
        os.environ["GRIDCREW_TEST_TEMPORAL_ADDRESS"],
        namespace=namespace,
        data_converter=DATA_CONVERTER,
        runtime=safe_temporal_runtime(),
    )
    await client.workflow_service.register_namespace(
        RegisterNamespaceRequest(
            namespace=namespace,
            workflow_execution_retention_period=Duration(seconds=86400),
        )
    )
    settings = Settings(
        env=Environment.TEST,
        database_url=SecretStr(application_url),
        temporal_address=os.environ["GRIDCREW_TEST_TEMPORAL_ADDRESS"],
        temporal_namespace=namespace,
        s3_endpoint=os.environ["GRIDCREW_TEST_S3_ENDPOINT"],
        s3_access_key=SecretStr(os.environ["GRIDCREW_TEST_S3_ACCESS_KEY"]),
        s3_secret_key=SecretStr(os.environ["GRIDCREW_TEST_S3_SECRET_KEY"]),
        s3_bucket="gridcrew-m2-s5-test",
        otel_exporter_otlp_endpoint=os.environ["GRIDCREW_TEST_OTLP_ENDPOINT"],
        otel_prometheus_metrics_url=os.environ["GRIDCREW_TEST_OTEL_METRICS_URL"],
    )
    collision = None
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
            task = await runtime.tasks.create_task(
                subject,
                business_key="s6-quarantine-" + uuid4().hex,
                workspace_id=ids["workspace"],
                employee_release_id=ids["release"],
                goal="Verify real native identity collision is not accepted as Task execution",
                risk_level="low",
                artifact_id=ids["artifact"],
                artifact_version=1,
                expected_checksum=checksum,
                require_approval=False,
                reason="Owned S6 transport isolation gate",
                idempotency_key=uuid4().hex,
            )
            workflow_id = task_workflow_id(ids["tenant"], task.id)
            # A real Server execution of another type/queue, without any Worker.
            # No fabricated response or business Task lifecycle/result is created.
            collision = await client.start_workflow(
                "S6OwnedIdentityCollision",
                id=workflow_id,
                task_queue="s6-owned-collision-" + uuid4().hex,
                execution_timeout=timedelta(seconds=120),
            )
            native = await collision.describe()
            assert native.workflow_type == "S6OwnedIdentityCollision"
            assert native.close_time is None
            dispatcher = TemporalDispatchService(
                runtime.authorization,
                SqlTemporalDispatchStore.from_engine(runtime.engine),
                TemporalTaskClient(client),
                environment="test",
            )
            observer = ExecutionObserver(SqlExecutionObservationReader(runtime.engine), client)
            metrics = ExecutionMetrics(runtime.observability.meter, freshness_seconds=90)
            evidence = []
            initial = await observer.observe()
            assert initial.available == frozenset(COMPONENTS)
            evidence.append(
                await export_snapshot(
                    initial,
                    metrics,
                    runtime.observability.meter_provider,
                    "gridcrew_m2_alert_active",
                    0,
                    alert_code="dispatch_quarantined",
                )
            )
            claimed = 0
            async with asyncio.timeout(40):
                while True:
                    result = await dispatcher.run_once("s6-owned-quarantine")
                    assert result.acknowledged == result.rejected == result.outcome_unknown == 0
                    claimed += result.claimed
                    async with runtime.engine.connect() as connection:
                        row = (
                            await connection.execute(
                                text(
                                    "SELECT status,attempt_count,last_error_code "
                                    "FROM temporal_dispatch_records "
                                    "WHERE tenant_id=:tenant AND target_id=:task AND kind='start'"
                                ),
                                {"tenant": ids["tenant"], "task": task.id},
                            )
                        ).one()
                    if row.status == "quarantined":
                        break
                    await asyncio.sleep(0.1)
            assert claimed == row.attempt_count == 5
            assert row.last_error_code == "temporal_start_failed"
            quarantined = await read_snapshot(
                observer,
                lambda snapshot: (
                    snapshot.available == frozenset(COMPONENTS)
                    and point_value(
                        snapshot, "dispatch.count", transport_kind="start", status="quarantined"
                    )
                    == 1
                ),
            )
            age = point_value(
                quarantined, "dispatch.oldest.age", transport_kind="start", status="quarantined"
            )
            assert age is not None and age >= 15
            evidence.append(
                await export_snapshot(
                    quarantined,
                    metrics,
                    runtime.observability.meter_provider,
                    "gridcrew_m2_alert_active",
                    1,
                    alert_code="dispatch_quarantined",
                )
            )
            # Terminate only this test-owned non-business collision. This is not
            # Task recovery and must not clear the product quarantine transport.
            await collision.terminate(reason="Close only the owned identity-conflict probe")
            history = await collision.fetch_history()
            assert history.events[-1].event_type == EventType.Value(
                "EVENT_TYPE_WORKFLOW_EXECUTION_TERMINATED"
            )
            assert not any(
                event.event_type == EventType.Value("EVENT_TYPE_WORKFLOW_TASK_COMPLETED")
                for event in history.events
            )
            after = await observer.observe()
            assert (
                point_value(after, "dispatch.count", transport_kind="start", status="quarantined")
                == 1
            )
            assert (await dispatcher.run_once("s6-owned-quarantine-after-close")).claimed == 0
            detail = await runtime.tasks.get_task(subject, task.id)
            assert detail.execution is None and detail.deliverables == ()
            async with runtime.engine.connect() as connection:
                assert (
                    await connection.scalar(
                        text(
                            "SELECT count(*) FROM workflow_execution_chains "
                            "WHERE tenant_id=:tenant "
                            "AND task_id=:task"
                        ),
                        {"tenant": ids["tenant"], "task": task.id},
                    )
                    == 0
                )
                assert (
                    await connection.scalar(
                        text(
                            "SELECT count(*) FROM activity_operations "
                            "WHERE tenant_id=:tenant AND task_id=:task"
                        ),
                        {"tenant": ids["tenant"], "task": task.id},
                    )
                    == 0
                )
            print(
                "S6_QUARANTINE_OBSERVATION_EVIDENCE "
                + json.dumps(
                    {
                        "database": database,
                        "namespace": namespace,
                        "task_id": str(task.id),
                        "workflow_id": workflow_id,
                        "collision_run_id": native.run_id,
                        "collision_status": "TERMINATED",
                        "task_execution_chains": 0,
                        "activity_operations": 0,
                        "deliverables": 0,
                        "attempt_count": claimed,
                        "dispatch_status": row.status,
                        "oldest_created_age_seconds": age,
                        "automatic_recovery": False,
                        "execution_observation": evidence,
                    },
                    sort_keys=True,
                )
            )
    finally:
        if collision is not None and (await collision.describe()).close_time is None:
            await collision.terminate(reason="Close only the owned identity-conflict probe")
        await migration_engine.dispose()
