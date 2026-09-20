from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect
from sqlalchemy.ext.asyncio import create_async_engine

ROOT = Path(__file__).resolve().parents[2]
M1_TABLES = {
    "access_roles",
    "artifact_evidence_links",
    "artifact_uploads",
    "artifact_versions",
    "artifacts",
    "audit_events",
    "browser_login_transactions",
    "browser_sessions",
    "digital_employees",
    "evidence",
    "external_identities",
    "inbox_receipts",
    "organization_memberships",
    "organizations",
    "outbox_events",
    "permission_policies",
    "permission_policy_versions",
    "position_template_versions",
    "position_templates",
    "positions",
    "principals",
    "projection_checkpoints",
    "role_assignments",
    "role_policy_bindings",
    "security_audit_events",
    "service_identities",
    "tenant_memberships",
    "tenants",
    "user_profiles",
    "workspace_memberships",
    "workspaces",
}


def isolated_database_url() -> str:
    value = os.environ.get("GRIDCREW_TEST_DATABASE_URL")
    if not value:
        pytest.skip("GRIDCREW_TEST_DATABASE_URL is required for M1 migration tests")
    if not value.rsplit("/", maxsplit=1)[-1].startswith("gridcrew_test"):
        pytest.fail("M1 migration tests refuse to alter a non-gridcrew_test database")
    return value


async def table_names_for(database_url: str) -> set[str]:
    engine = create_async_engine(database_url)
    async with engine.connect() as connection:
        table_names = await connection.run_sync(lambda sync: set(inspect(sync).get_table_names()))
    await engine.dispose()
    return table_names


@pytest.mark.integration
def test_empty_m0_and_m1_migration_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    database_url = isolated_database_url()
    monkeypatch.setenv("GRIDCREW_DATABASE_URL", database_url)
    config = Config(ROOT / "migrations/alembic.ini")

    command.downgrade(config, "base")
    command.upgrade(config, "head")

    table_names = asyncio.run(table_names_for(database_url))
    assert M1_TABLES <= table_names

    command.downgrade(config, "0001_platform_metadata")
    command.upgrade(config, "head")
