"""Real dispatcher process: empty owned scope, Collector and normal SIGTERM."""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
from typing import Any
from uuid import uuid4

import httpx
import pytest
from alembic import command
from alembic.config import Config
from google.protobuf.duration_pb2 import Duration
from gridcrew_dispatcher.observation import COMPONENTS, ExecutionObserver
from gridcrew_observability import parse_gridcrew_metrics
from gridcrew_persistence.observation import SqlExecutionObservationReader
from gridcrew_temporal_workflows import DATA_CONVERTER
from sqlalchemy import event, text
from sqlalchemy.engine import Connection, make_url
from sqlalchemy.ext.asyncio import create_async_engine
from temporalio.api.workflowservice.v1 import RegisterNamespaceRequest
from temporalio.client import Client

from tests.integration.test_m2_s6_migrations import CONTAINER, _docker, _sql
from tests.integration.test_m2_task_delivery import ROOT, _database_urls
from tests.integration.test_m2_worker_health import OwnedProcess, _environment


async def _collector_instances() -> tuple[set[str], str]:
    async with httpx.AsyncClient(timeout=3, trust_env=False) as client:
        response = await client.get(os.environ["GRIDCREW_TEST_OTEL_METRICS_URL"])
        response.raise_for_status()
        assert len(response.content) <= 1024 * 1024
    lines = "\n".join(
        line
        for line in response.text.splitlines()
        if line.startswith("gridcrew_m2_") and 'job="gridcrew-dispatcher"' in line
    )
    return set(re.findall(r'instance="([0-9a-f-]{36})"', lines)), lines


@pytest.mark.integration
async def test_real_dispatcher_metrics_read_only_scope_and_graceful_stop() -> None:
    for name in (
        "GRIDCREW_TEST_OTLP_ENDPOINT",
        "GRIDCREW_TEST_OTEL_METRICS_URL",
        "GRIDCREW_TEST_TEMPORAL_ADDRESS",
    ):
        if not os.environ.get(name):
            pytest.fail(f"Dispatcher observation gate requires actual {name}; not skipped")
    migration_url, application_url = _database_urls()
    inspected = json.loads(await _docker("inspect", CONTAINER))[0]
    binding = inspected["NetworkSettings"]["Ports"].get("5432/tcp", [])
    source = make_url(migration_url)
    if (
        inspected["Name"] != f"/{CONTAINER}"
        or inspected["Config"]["Labels"].get("com.docker.compose.project") != "gridcrew-m1-m2s3"
        or inspected["Config"]["Labels"].get("com.docker.compose.service") != "postgres"
        or not inspected["State"]["Running"]
        or inspected["State"]["Paused"]
        or inspected["State"].get("Health", {}).get("Status") != "healthy"
        or source.host != "127.0.0.1"
        or len(binding) != 1
        or binding[0]["HostIp"] != "127.0.0.1"
        or int(binding[0]["HostPort"]) != source.port
    ):
        raise RuntimeError("Dispatcher gate refuses an unverified database service")
    database = "gridcrew_test_s6_observation_" + uuid4().hex
    await _sql(f'CREATE DATABASE "{database}" OWNER gridcrew_migrator')
    await _sql(
        f'REVOKE CONNECT ON DATABASE "{database}" FROM PUBLIC; '
        f'GRANT CONNECT ON DATABASE "{database}" TO gridcrew, gridcrew_migrator'
    )
    await _docker(
        "exec",
        CONTAINER,
        "psql",
        "-U",
        "postgres",
        "-d",
        database,
        "-v",
        "ON_ERROR_STOP=1",
        "-c",
        "REVOKE CREATE ON SCHEMA public FROM PUBLIC; GRANT USAGE ON SCHEMA public TO gridcrew; "
        "ALTER DEFAULT PRIVILEGES FOR ROLE gridcrew_migrator IN SCHEMA public "
        "GRANT SELECT, INSERT, UPDATE ON TABLES TO gridcrew",
    )
    migration_url = source.set(database=database).render_as_string(hide_password=False)
    application_url = (
        make_url(application_url).set(database=database).render_as_string(hide_password=False)
    )
    config = Config(ROOT / "migrations/alembic.ini")
    config.set_main_option("sqlalchemy.url", migration_url.replace("%", "%%"))
    # Alembic env uses the explicit test environment; confine it to this test.
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("GRIDCREW_TEST_DATABASE_URL", migration_url)
        patch.setenv("GRIDCREW_DATABASE_URL", migration_url)
        await asyncio.to_thread(command.upgrade, config, "head")
    engine = create_async_engine(application_url)
    namespace = "s6-observation-" + uuid4().hex
    admin = await Client.connect(os.environ["GRIDCREW_TEST_TEMPORAL_ADDRESS"])
    await admin.workflow_service.register_namespace(
        RegisterNamespaceRequest(
            namespace=namespace, workflow_execution_retention_period=Duration(seconds=86400)
        )
    )
    client = await Client.connect(
        os.environ["GRIDCREW_TEST_TEMPORAL_ADDRESS"],
        namespace=namespace,
        data_converter=DATA_CONVERTER,
    )
    read_only: list[str] = []

    def verify_read_only(
        connection: Connection,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: Any,
        executemany: bool,
    ) -> None:
        if statement == "SELECT CURRENT_TIMESTAMP":
            read_only.append(connection.exec_driver_sql("SHOW transaction_read_only").scalar_one())

    event.listen(engine.sync_engine, "before_cursor_execute", verify_read_only)
    owned = None
    try:
        snapshot = await ExecutionObserver(SqlExecutionObservationReader(engine), client).observe()
        assert snapshot.available == frozenset(COMPONENTS)
        assert all(point.value == 0 for point in snapshot.points)
        assert read_only == ["on"]
        old_instances, _ = await _collector_instances()
        # Required Settings value, unused by dispatcher (no health socket).
        environment = _environment("tool", namespace, 9101)
        environment.update(
            {
                "GRIDCREW_SERVICE_NAME": "gridcrew-dispatcher",
                "GRIDCREW_DATABASE_URL": application_url,
                "GRIDCREW_EXECUTION_OBSERVATION_INTERVAL_SECONDS": "1",
                "GRIDCREW_EXECUTION_OBSERVATION_MAX_RUNS": "1",
                "GRIDCREW_EXECUTION_OBSERVATION_MAX_SCHEDULES": "1",
            }
        )
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            "from gridcrew_dispatcher.main import run; run()",
            cwd=ROOT,
            env=environment,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        owned = OwnedProcess("dispatcher", process, 0)
        owned.reader = asyncio.create_task(owned.read_output())
        instance = None
        for _ in range(450):
            assert process.returncode is None, "Dispatcher exited before a real metric observation"
            instances, lines = await _collector_instances()
            newly_seen = instances - old_instances
            if newly_seen:
                assert len(newly_seen) == 1
                instance = newly_seen.pop()
                actual = parse_gridcrew_metrics(
                    "\n".join(
                        line for line in lines.splitlines() if f'instance="{instance}"' in line
                    )
                )
                if {
                    sample.labels.get("component")
                    for sample in actual
                    if sample.name == "gridcrew_m2_observation_available" and sample.value == 1
                } == set(COMPONENTS):
                    break
            await asyncio.sleep(0.1)
        assert instance is not None
        assert {
            sample.labels.get("component")
            for sample in actual
            if sample.name == "gridcrew_m2_observation_available" and sample.value == 1
        } == set(COMPONENTS)
        await owned.stop()
        assert process.returncode == 0
        output = owned.output.decode(errors="replace")
        assert '"temporal_dispatcher_started"' in output
        assert '"temporal_dispatcher_stopped"' in output
        assert '"temporal_dispatch_batch_failed"' not in output
        for _ in range(150):
            _, lines = await _collector_instances()
            actual = parse_gridcrew_metrics(
                "\n".join(line for line in lines.splitlines() if f'instance="{instance}"' in line)
            )
            if {
                sample.labels.get("component")
                for sample in actual
                if sample.name == "gridcrew_m2_observation_available" and sample.value == 0
            } == set(COMPONENTS):
                break
            await asyncio.sleep(0.1)
        assert {
            sample.labels.get("component")
            for sample in actual
            if sample.name == "gridcrew_m2_observation_available" and sample.value == 0
        } == set(COMPONENTS)
        async with engine.connect() as connection:
            assert await connection.scalar(text("SELECT count(*) FROM tasks")) == 0
            assert (
                await connection.scalar(text("SELECT count(*) FROM temporal_dispatch_records")) == 0
            )
        print(
            "S6_DISPATCHER_OBSERVATION_EVIDENCE "
            + json.dumps(
                {
                    "database": database,
                    "namespace": namespace,
                    "tasks": 0,
                    "sql_read_only": read_only,
                    "observed_components": list(COMPONENTS),
                    "natural_exit_code": process.returncode,
                    "stopped_available": 0,
                }
            )
        )
    finally:
        if owned is not None:
            await owned.stop()
        await engine.dispose()
    # Retain the exact empty database and namespace, no drop or old-task writes.
