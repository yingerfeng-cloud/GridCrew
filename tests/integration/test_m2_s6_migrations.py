"""Fresh disposable databases only; SQL fixtures test guards, not native execution evidence."""

from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from asyncpg import PostgresError  # type: ignore[import-untyped]
from gridcrew_persistence.models import Task, WorkflowExecutionRun, WorkflowWorkerBuildObservation
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from scripts.m2_verification_scope import isolated_project
from tests.integration.test_m2_task_delivery import ROOT, _database_urls, _seed_task_source

PROJECT = isolated_project()
CONTAINER = f"{PROJECT}-postgres-1"


async def _docker(*arguments: str) -> str:
    process = await asyncio.create_subprocess_exec(
        "docker",
        *arguments,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    output, error = await asyncio.wait_for(process.communicate(), timeout=20)
    if process.returncode != 0:
        raise RuntimeError("owned migration database operation failed: " + error.decode())
    return output.decode().strip()


async def _sql(statement: str) -> str:
    return await _docker(
        "exec",
        CONTAINER,
        "psql",
        "-U",
        "postgres",
        "-d",
        "postgres",
        "-v",
        "ON_ERROR_STOP=1",
        "-tA",
        "-c",
        statement,
    )


@pytest.mark.integration
@pytest.mark.parametrize(
    "guard_revision",
    [None, "0014_m2_continued_runs", "0015_m2_worker_builds", "0016_m2_worker_build_scope"],
)
async def test_fresh_s6_migrations_roundtrip_and_refuse_loss_of_existing_facts(
    monkeypatch: pytest.MonkeyPatch,
    guard_revision: str | None,
) -> None:
    source_url, _ = _database_urls()
    source = make_url(source_url)
    inspected = json.loads(await _docker("inspect", CONTAINER))[0]
    labels = inspected["Config"]["Labels"]
    bindings = inspected["NetworkSettings"]["Ports"]["5432/tcp"]
    if (
        inspected["Name"] != "/" + CONTAINER
        or labels.get("com.docker.compose.project") != PROJECT
        or labels.get("com.docker.compose.service") != "postgres"
        or not inspected["State"]["Running"]
        or inspected["State"]["Paused"]
        or inspected["State"].get("Health", {}).get("Status") != "healthy"
        or source.host != "127.0.0.1"
        or len(bindings) != 1
        or bindings[0]["HostIp"] != "127.0.0.1"
        or int(bindings[0]["HostPort"]) != source.port
    ):
        raise RuntimeError("migration test refuses an unverified database service")
    database = "gridcrew_test_s6_migration_" + uuid4().hex
    assert re.fullmatch("gridcrew_test_s6_migration_[0-9a-f]{32}", database)
    created = False
    engine = None
    try:
        # Failure (including name collision) never authorizes cleanup of an existing database.
        await _sql(f'CREATE DATABASE "{database}" OWNER gridcrew_migrator')
        created = True
        migration_url = source.set(database=database).render_as_string(hide_password=False)
        monkeypatch.setenv("GRIDCREW_DATABASE_URL", migration_url)
        configuration = Config(ROOT / "migrations/alembic.ini")
        await asyncio.to_thread(command.upgrade, configuration, "head")
        await asyncio.to_thread(command.check, configuration)
        if guard_revision is None:
            await asyncio.to_thread(
                command.downgrade, configuration, "0009_artifact_security_scope"
            )
            await asyncio.to_thread(command.upgrade, configuration, "head")
            await asyncio.to_thread(command.check, configuration)
            return
        await asyncio.to_thread(command.downgrade, configuration, guard_revision)
        engine = create_async_engine(migration_url)
        ids, _ = await _seed_task_source(engine)
        task_id, run_id = uuid4(), str(uuid4())
        now = datetime.now(UTC)
        sessions = async_sessionmaker(engine)
        async with sessions() as session, session.begin():
            session.add(
                Task(
                    id=task_id,
                    tenant_id=ids["tenant"],
                    business_key="s6-migration-guard-fixture",
                    organization_id=ids["organization"],
                    workspace_id=ids["workspace"],
                    requester_principal_id=ids["owner"],
                    owner_principal_id=ids["owner"],
                    employee_release_id=ids["release"],
                    goal="SQL migration guard fixture, no Workflow",
                    risk_level="low",
                    input_manifest={"schema_version": 1},
                    input_digest="a" * 64,
                    version=1,
                )
            )
            await session.flush()
            session.add(
                WorkflowExecutionRun(
                    tenant_id=ids["tenant"],
                    task_id=task_id,
                    run_generation=1,
                    run_id=run_id,
                    parent_run_id=None,
                    worker_build_id="migration-only-fixture",
                    started_at=now,
                    closed_at=now,
                    close_status="continued_as_new",
                    close_event_id=2,
                )
            )
            await session.flush()
            if guard_revision != "0014_m2_continued_runs":
                session.add(
                    WorkflowWorkerBuildObservation(
                        tenant_id=ids["tenant"],
                        task_id=task_id,
                        run_id=run_id,
                        event_id=2,
                        build_id="migration-only-fixture",
                        observed_at=now,
                    )
                )
        target = {
            "0014_m2_continued_runs": "0013_m2_reconcile_fairness",
            "0015_m2_worker_builds": "0014_m2_continued_runs",
            "0016_m2_worker_build_scope": "0015_m2_worker_builds",
        }[guard_revision]
        with pytest.raises(PostgresError) as refusal:
            await asyncio.to_thread(command.downgrade, configuration, target)
        if guard_revision == "0014_m2_continued_runs":
            assert refusal.value.sqlstate == "23514"
            assert refusal.value.constraint_name == "ck_workflow_execution_runs_close_status"
        else:
            assert refusal.value.sqlstate == "P0001"
            assert "preserved Worker build evidence" in str(refusal.value)
        async with engine.connect() as connection:
            assert (
                await connection.scalar(text("SELECT version_num FROM alembic_version"))
                == guard_revision
            )
            assert (
                await connection.scalar(
                    text(
                        "SELECT count(*) FROM workflow_execution_runs "
                        "WHERE close_status='continued_as_new'"
                    )
                )
                == 1
            )
            if guard_revision != "0014_m2_continued_runs":
                assert (
                    await connection.scalar(
                        text("SELECT count(*) FROM workflow_worker_build_observations")
                    )
                    == 1
                )
            else:
                definition = await connection.scalar(
                    text(
                        "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                        "WHERE conname='ck_workflow_execution_runs_close_status'"
                    )
                )
                assert "continued_as_new" in str(definition)
        await asyncio.to_thread(command.upgrade, configuration, "head")
        await asyncio.to_thread(command.check, configuration)
    finally:
        if engine is not None:
            await engine.dispose()
        if created:
            owners = dict(
                line.split("|", 1)
                for line in (
                    await _sql(
                        "SELECT datname, pg_get_userbyid(datdba) FROM pg_database "
                        "WHERE datname LIKE 'gridcrew_test_s6_migration_%'"
                    )
                ).splitlines()
            )
            assert owners.get(database) == "gridcrew_migrator"
            await _sql(f'DROP DATABASE "{database}"')
