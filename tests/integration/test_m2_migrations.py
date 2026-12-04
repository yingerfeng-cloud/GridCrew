from __future__ import annotations

import asyncio
import json
import os
import re
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from tests.integration.test_m2_s6_migrations import CONTAINER, PROJECT, _docker, _sql

ROOT = Path(__file__).resolve().parents[2]
M2_TABLES = {
    "activity_operations",
    "approval_decisions",
    "approval_rounds",
    "approvals",
    "command_receipts",
    "compensation_receipts",
    "employee_release_policy_references",
    "employee_releases",
    "execution_projections",
    "execution_timeline_events",
    "input_requests",
    "input_revision_artifacts",
    "input_revisions",
    "schedule_bindings",
    "schedule_occurrences",
    "schedule_revisions",
    "task_commands",
    "task_deliverables",
    "task_input_artifacts",
    "tasks",
    "temporal_dispatch_records",
    "workflow_execution_chains",
    "workflow_execution_runs",
}


def isolated_database_url() -> str:
    value = os.environ.get("GRIDCREW_TEST_DATABASE_URL")
    if not value:
        pytest.skip("GRIDCREW_TEST_DATABASE_URL is required for M2 migration tests")
    if not value.rsplit("/", maxsplit=1)[-1].startswith("gridcrew_test"):
        pytest.fail("M2 migration tests refuse to alter a non-gridcrew_test database")
    return value


async def fresh_owned_database(source_url: str) -> tuple[str, str]:
    """Keep M2 roundtrip DDL away from any prior native execution evidence."""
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
        raise RuntimeError("M2 migration requires the exact healthy owned PostgreSQL service")
    database = "gridcrew_test_m2_migration_" + uuid4().hex
    assert re.fullmatch(r"gridcrew_test_m2_migration_[0-9a-f]{32}", database)
    await _sql(f'CREATE DATABASE "{database}" OWNER gridcrew_migrator')
    return source.set(database=database).render_as_string(hide_password=False), database


async def remove_successful_owned_database(database: str) -> None:
    if not re.fullmatch(r"gridcrew_test_m2_migration_[0-9a-f]{32}", database):
        raise RuntimeError("M2 migration cleanup target is not owned")
    owners = dict(
        line.split("|", 1)
        for line in (
            await _sql(
                "SELECT datname, pg_get_userbyid(datdba) FROM pg_database "
                "WHERE datname LIKE 'gridcrew_test_m2_migration_%'"
            )
        ).splitlines()
    )
    if owners.get(database) != "gridcrew_migrator":
        raise RuntimeError("M2 migration cleanup database owner differs")
    await _sql(f'DROP DATABASE "{database}"')


async def table_names_for(database_url: str) -> set[str]:
    engine = create_async_engine(database_url)
    async with engine.connect() as connection:
        names = await connection.run_sync(lambda sync: set(inspect(sync).get_table_names()))
    await engine.dispose()
    return names


async def insert_and_find_m1_sentinel(database_url: str) -> str:
    engine = create_async_engine(database_url)
    sentinel_id = uuid4()
    actor_id = uuid4()
    business_key = f"m2-migration-{sentinel_id}"
    async with engine.begin() as connection:
        await connection.execute(
            text(
                "INSERT INTO principals (id, actor_type, status, display_name, version) "
                "VALUES (:id, 'system', 'active', 'M2 migration sentinel', 1)"
            ),
            {"id": actor_id},
        )
        await connection.execute(
            text(
                "INSERT INTO tenants "
                "(id, business_key, name, status, version, created_by, updated_by) "
                "VALUES (:id, :key, 'M2 migration sentinel', 'active', 1, :actor, :actor)"
            ),
            {"id": sentinel_id, "key": business_key, "actor": actor_id},
        )
    await engine.dispose()
    return business_key


async def m1_sentinel_exists(database_url: str, business_key: str) -> bool:
    engine = create_async_engine(database_url)
    async with engine.connect() as connection:
        present = await connection.scalar(
            text("SELECT EXISTS (SELECT 1 FROM tenants WHERE business_key = :key)"),
            {"key": business_key},
        )
    await engine.dispose()
    return bool(present)


@pytest.mark.integration
def test_empty_and_m1_upgrade_downgrade_paths_preserve_m1_facts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_url = isolated_database_url()
    database_url, owned_database = asyncio.run(fresh_owned_database(source_url))
    monkeypatch.setenv("GRIDCREW_DATABASE_URL", database_url)
    config = Config(ROOT / "migrations/alembic.ini")

    command.downgrade(config, "base")
    command.upgrade(config, "head")
    assert M2_TABLES <= asyncio.run(table_names_for(database_url))

    command.downgrade(config, "0009_artifact_security_scope")
    assert not (M2_TABLES & asyncio.run(table_names_for(database_url)))
    business_key = asyncio.run(insert_and_find_m1_sentinel(database_url))

    command.upgrade(config, "head")
    assert M2_TABLES <= asyncio.run(table_names_for(database_url))
    assert asyncio.run(m1_sentinel_exists(database_url, business_key))

    command.downgrade(config, "0009_artifact_security_scope")
    assert not (M2_TABLES & asyncio.run(table_names_for(database_url)))
    assert asyncio.run(m1_sentinel_exists(database_url, business_key))

    command.upgrade(config, "head")
    assert M2_TABLES <= asyncio.run(table_names_for(database_url))
    asyncio.run(remove_successful_owned_database(owned_database))
