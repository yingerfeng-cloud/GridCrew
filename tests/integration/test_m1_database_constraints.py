from __future__ import annotations

import os
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from gridcrew_domain import TenantScope
from gridcrew_persistence import Organization, SqlAlchemyUnitOfWork, Tenant
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import (
    AsyncConnection,
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm.exc import StaleDataError

ROOT = Path(__file__).resolve().parents[2]


def isolated_database_url() -> str:
    value = os.environ.get("GRIDCREW_TEST_DATABASE_URL")
    if not value:
        pytest.skip("GRIDCREW_TEST_DATABASE_URL is required for M1 database tests")
    if not value.rsplit("/", maxsplit=1)[-1].startswith("gridcrew_test"):
        pytest.fail("M1 database tests refuse to alter a non-gridcrew_test database")
    return value


@pytest.fixture
def migrated_database_url() -> str:
    value = isolated_database_url()
    os.environ["GRIDCREW_DATABASE_URL"] = value
    command.upgrade(Config(ROOT / "migrations/alembic.ini"), "head")
    return value


@pytest.fixture
async def engine(migrated_database_url: str) -> AsyncIterator[AsyncEngine]:
    value = create_async_engine(migrated_database_url)
    yield value
    await value.dispose()


async def seed_two_tenants(connection: AsyncConnection) -> tuple[UUID, UUID, UUID, UUID]:
    actor_id = uuid4()
    tenant_a = uuid4()
    tenant_b = uuid4()
    organization_a = uuid4()
    await connection.execute(
        text(
            "INSERT INTO principals "
            "(id, actor_type, status, display_name, version) "
            "VALUES (:id, 'system', 'active', 'M1 Test Actor', 1)"
        ),
        {"id": actor_id},
    )
    await connection.execute(
        text(
            "INSERT INTO tenants "
            "(id, business_key, name, status, version, created_by, updated_by) VALUES "
            "(:a, :key_a, 'Tenant A', 'active', 1, :actor, :actor), "
            "(:b, :key_b, 'Tenant B', 'active', 1, :actor, :actor)"
        ),
        {
            "a": tenant_a,
            "b": tenant_b,
            "key_a": f"tenant-{tenant_a}",
            "key_b": f"tenant-{tenant_b}",
            "actor": actor_id,
        },
    )
    await connection.execute(
        text(
            "INSERT INTO organizations "
            "(id, tenant_id, business_key, name, status, version, created_by, updated_by) "
            "VALUES (:id, :tenant, 'root', 'Root', 'active', 1, :actor, :actor)"
        ),
        {"id": organization_a, "tenant": tenant_a, "actor": actor_id},
    )
    return actor_id, tenant_a, tenant_b, organization_a


@pytest.mark.integration
async def test_cross_tenant_foreign_keys_and_scoped_repository(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        transaction = await connection.begin()
        actor_id, tenant_a, tenant_b, organization_a = await seed_two_tenants(connection)
        with pytest.raises(IntegrityError):
            async with connection.begin_nested():
                await connection.execute(
                    text(
                        "INSERT INTO workspaces "
                        "(id, tenant_id, organization_id, business_key, name, status, version, "
                        "created_by, updated_by) VALUES "
                        "(:id, :tenant, :organization, 'cross-scope', 'Invalid', 'active', 1, "
                        ":actor, :actor)"
                    ),
                    {
                        "id": uuid4(),
                        "tenant": tenant_b,
                        "organization": organization_a,
                        "actor": actor_id,
                    },
                )
        await transaction.rollback()

    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with sessions.begin() as session:
        actor_id, tenant_a, tenant_b, organization_a = await seed_two_tenants(
            await session.connection()
        )
    async with SqlAlchemyUnitOfWork(sessions) as unit_of_work:
        repository = unit_of_work.repository(Organization, TenantScope(tenant_b))
        assert await repository.get(organization_a) is None
        with pytest.raises(ValueError, match="repository scope"):
            await repository.add(
                Organization(
                    id=uuid4(),
                    tenant_id=tenant_a,
                    business_key="wrong-repository",
                    name="Wrong Repository",
                    status="active",
                    version=1,
                    created_by=actor_id,
                    updated_by=actor_id,
                )
            )
        await unit_of_work.rollback()
    async with engine.begin() as connection:
        await connection.execute(
            text("DELETE FROM organizations WHERE id = :id"), {"id": organization_a}
        )
        await connection.execute(
            text("DELETE FROM tenants WHERE id IN (:a, :b)"), {"a": tenant_a, "b": tenant_b}
        )
        await connection.execute(text("DELETE FROM principals WHERE id = :id"), {"id": actor_id})


@pytest.mark.integration
async def test_organization_ancestor_cycle_is_rejected(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        transaction = await connection.begin()
        actor_id, tenant_a, _, organization_a = await seed_two_tenants(connection)
        organization_b = uuid4()
        await connection.execute(
            text(
                "INSERT INTO organizations "
                "(id, tenant_id, business_key, parent_id, name, status, version, "
                "created_by, updated_by) VALUES "
                "(:id, :tenant, 'child', :parent, 'Child', 'active', 1, :actor, :actor)"
            ),
            {
                "id": organization_b,
                "tenant": tenant_a,
                "parent": organization_a,
                "actor": actor_id,
            },
        )
        with pytest.raises(DBAPIError, match="organization hierarchy cycle"):
            async with connection.begin_nested():
                await connection.execute(
                    text("UPDATE organizations SET parent_id = :parent WHERE id = :id"),
                    {"parent": organization_b, "id": organization_a},
                )
        await transaction.rollback()


@pytest.mark.integration
async def test_policy_versions_are_immutable(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        transaction = await connection.begin()
        actor_id, tenant_a, _, _ = await seed_two_tenants(connection)
        policy_id = uuid4()
        await connection.execute(
            text(
                "INSERT INTO permission_policies "
                "(id, tenant_id, business_key, created_by, updated_by) "
                "VALUES (:id, :tenant, 'immutable-policy', :actor, :actor)"
            ),
            {"id": policy_id, "tenant": tenant_a, "actor": actor_id},
        )
        await connection.execute(
            text(
                "INSERT INTO permission_policy_versions "
                "(tenant_id, policy_id, version, effect, actions, conditions, schema_version, "
                "checksum, created_by) VALUES "
                "(:tenant, :policy, 1, 'allow', '[\"workspace.read\"]', '{}', 1, :checksum, "
                ":actor)"
            ),
            {
                "tenant": tenant_a,
                "policy": policy_id,
                "checksum": "a" * 64,
                "actor": actor_id,
            },
        )
        with pytest.raises(DBAPIError, match="immutable platform record"):
            async with connection.begin_nested():
                await connection.execute(
                    text(
                        "UPDATE permission_policy_versions SET effect = 'deny' "
                        "WHERE tenant_id = :tenant AND policy_id = :policy AND version = 1"
                    ),
                    {"tenant": tenant_a, "policy": policy_id},
                )
        await transaction.rollback()


@pytest.mark.integration
async def test_service_identity_requires_a_service_principal(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        transaction = await connection.begin()
        actor_id, tenant_a, _, _ = await seed_two_tenants(connection)
        await connection.execute(
            text(
                "INSERT INTO tenant_memberships "
                "(id, tenant_id, principal_id, status, version, created_by, updated_by) "
                "VALUES (:id, :tenant, :principal, 'active', 1, :principal, :principal)"
            ),
            {"id": uuid4(), "tenant": tenant_a, "principal": actor_id},
        )
        with pytest.raises(DBAPIError, match="principal must be service"):
            async with connection.begin_nested():
                await connection.execute(
                    text(
                        "INSERT INTO service_identities "
                        "(id, tenant_id, principal_id, business_key, credential_ref, purpose, "
                        "status, version, created_by, updated_by) VALUES "
                        "(:id, :tenant, :principal, 'invalid-service', 'secret://invalid', "
                        "'test', 'active', 1, :principal, :principal)"
                    ),
                    {"id": uuid4(), "tenant": tenant_a, "principal": actor_id},
                )
        await transaction.rollback()


@pytest.mark.integration
async def test_application_role_cannot_rewrite_append_only_facts(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        role_exists = await connection.scalar(
            text("SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'gridcrew')")
        )
        if not role_exists:
            pytest.skip("local gridcrew application role is not provisioned")
        for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE"):
            assert (
                await connection.scalar(
                    text("SELECT has_table_privilege('gridcrew', 'alembic_version', :privilege)"),
                    {"privilege": privilege},
                )
                is False
            )
        for table_name in (
            "permission_policy_versions",
            "position_template_versions",
            "evidence",
            "audit_events",
            "security_audit_events",
            "inbox_receipts",
        ):
            can_update = await connection.scalar(
                text("SELECT has_table_privilege('gridcrew', :table_name, 'UPDATE')"),
                {"table_name": table_name},
            )
            can_delete = await connection.scalar(
                text("SELECT has_table_privilege('gridcrew', :table_name, 'DELETE')"),
                {"table_name": table_name},
            )
            can_select = await connection.scalar(
                text("SELECT has_table_privilege('gridcrew', :table_name, 'SELECT')"),
                {"table_name": table_name},
            )
            can_insert = await connection.scalar(
                text("SELECT has_table_privilege('gridcrew', :table_name, 'INSERT')"),
                {"table_name": table_name},
            )
            assert can_update is False, table_name
            assert can_delete is False, table_name
            assert can_select is True, table_name
            assert can_insert is True, table_name


@pytest.mark.integration
async def test_sqlalchemy_optimistic_lock_rejects_stale_write(engine: AsyncEngine) -> None:
    actor_id = uuid4()
    tenant_id = uuid4()
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with sessions.begin() as setup:
        await setup.execute(
            text(
                "INSERT INTO principals "
                "(id, actor_type, status, display_name, version) "
                "VALUES (:id, 'system', 'active', 'Lock Actor', 1)"
            ),
            {"id": actor_id},
        )
        setup.add(
            Tenant(
                id=tenant_id,
                business_key=f"lock-{tenant_id}",
                name="Initial",
                status="active",
                created_by=actor_id,
                updated_by=actor_id,
            )
        )

    first = AsyncSession(engine, expire_on_commit=False)
    second = AsyncSession(engine, expire_on_commit=False)
    try:
        first_tenant = await first.get(Tenant, tenant_id)
        second_tenant = await second.get(Tenant, tenant_id)
        assert first_tenant is not None and second_tenant is not None
        first_tenant.name = "First update"
        await first.commit()
        assert first_tenant.version == 2
        second_tenant.name = "Stale update"
        with pytest.raises(StaleDataError):
            await second.commit()
        await second.rollback()
    finally:
        await first.close()
        await second.close()

    async with engine.begin() as cleanup:
        await cleanup.execute(text("DELETE FROM tenants WHERE id = :id"), {"id": tenant_id})
        await cleanup.execute(text("DELETE FROM principals WHERE id = :id"), {"id": actor_id})
