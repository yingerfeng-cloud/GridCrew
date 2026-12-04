from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from gridcrew_application import ActorContext, AuthenticationMethod, MutationMetadata
from gridcrew_domain import ActorType
from gridcrew_persistence import SqlExecutionFactStore
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

ROOT = Path(__file__).resolve().parents[2]


def database_urls() -> tuple[str, str]:
    migration_url = os.environ.get("GRIDCREW_TEST_DATABASE_URL")
    application_url = os.environ.get("GRIDCREW_TEST_APP_DATABASE_URL")
    if not migration_url or not application_url:
        pytest.skip("isolated migration and application database URLs are required")
    if not migration_url.rsplit("/", maxsplit=1)[-1].startswith("gridcrew_test"):
        pytest.fail("M2 execution tests refuse to alter a non-gridcrew_test database")
    if not application_url.rsplit("/", maxsplit=1)[-1].startswith("gridcrew_test"):
        pytest.fail("M2 execution tests require a gridcrew_test application database")
    return migration_url, application_url


@pytest.fixture
async def engines(
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[tuple[AsyncEngine, AsyncEngine]]:
    migration_url, application_url = database_urls()
    monkeypatch.setenv("GRIDCREW_DATABASE_URL", migration_url)
    await asyncio.to_thread(command.upgrade, Config(ROOT / "migrations/alembic.ini"), "head")
    migration_engine = create_async_engine(migration_url)
    application_engine = create_async_engine(application_url)
    yield migration_engine, application_engine
    await migration_engine.dispose()
    await application_engine.dispose()


async def seed_release_dependencies(connection: AsyncConnection) -> dict[str, UUID]:
    ids = {
        name: uuid4()
        for name in (
            "system",
            "owner",
            "employee_principal",
            "tenant",
            "other_tenant",
            "owner_membership",
            "employee_membership",
            "organization",
            "workspace",
            "template",
            "position",
            "employee",
            "policy",
        )
    }
    await connection.execute(
        text(
            "INSERT INTO principals (id, actor_type, status, display_name, version) VALUES "
            "(:system, 'system', 'active', 'M2 fixture', 1), "
            "(:owner, 'human', 'active', 'M2 owner', 1), "
            "(:employee_principal, 'digital_employee', 'active', 'M2 employee', 1)"
        ),
        ids,
    )
    await connection.execute(
        text(
            "INSERT INTO tenants "
            "(id, business_key, name, status, version, created_by, updated_by) VALUES "
            "(:tenant, :tenant_key, 'M2 execution', 'active', 1, :system, :system), "
            "(:other_tenant, :other_key, 'M2 other', 'active', 1, :system, :system)"
        ),
        {
            **ids,
            "tenant_key": f"m2-execution-{ids['tenant']}",
            "other_key": f"m2-other-{ids['other_tenant']}",
        },
    )
    for membership_id, principal_id in (
        (ids["owner_membership"], ids["owner"]),
        (ids["employee_membership"], ids["employee_principal"]),
    ):
        await connection.execute(
            text(
                "INSERT INTO tenant_memberships "
                "(id, tenant_id, principal_id, status, version, created_by, updated_by) "
                "VALUES (:id, :tenant, :principal, 'active', 1, :system, :system)"
            ),
            {
                "id": membership_id,
                "tenant": ids["tenant"],
                "principal": principal_id,
                "system": ids["system"],
            },
        )
    await connection.execute(
        text(
            "INSERT INTO organizations "
            "(id, tenant_id, business_key, name, status, version, created_by, updated_by) "
            "VALUES (:organization, :tenant, 'root', 'Root', 'active', 1, :system, :system)"
        ),
        ids,
    )
    await connection.execute(
        text(
            "INSERT INTO workspaces "
            "(id, tenant_id, organization_id, business_key, name, status, version, "
            "created_by, updated_by) VALUES "
            "(:workspace, :tenant, :organization, 'operations', 'Operations', 'active', 1, "
            ":system, :system)"
        ),
        ids,
    )
    await connection.execute(
        text(
            "INSERT INTO position_templates "
            "(id, tenant_id, business_key, status, created_by, updated_by) VALUES "
            "(:template, :tenant, 'file-verifier', 'active', :system, :system)"
        ),
        ids,
    )
    await connection.execute(
        text(
            "INSERT INTO position_template_versions "
            "(tenant_id, template_id, version, name, responsibilities, schema_version, "
            "checksum, created_by) VALUES "
            "(:tenant, :template, 1, 'File verifier', '[\"verify files\"]', 1, "
            ":checksum, :system)"
        ),
        {**ids, "checksum": "b" * 64},
    )
    await connection.execute(
        text(
            "UPDATE position_templates SET current_version = 1 "
            "WHERE tenant_id = :tenant AND id = :template"
        ),
        ids,
    )
    await connection.execute(
        text(
            "INSERT INTO positions "
            "(id, tenant_id, organization_id, template_id, template_version, business_key, "
            "status, version, created_by, updated_by) VALUES "
            "(:position, :tenant, :organization, :template, 1, 'file-verifier', 'active', 1, "
            ":system, :system)"
        ),
        ids,
    )
    await connection.execute(
        text(
            "INSERT INTO digital_employees "
            "(id, tenant_id, principal_id, owner_principal_id, position_id, active_release_id, "
            "business_key, status, version, created_by, updated_by) VALUES "
            "(:employee, :tenant, :employee_principal, :owner, :position, NULL, "
            "'file-verifier', 'active', 1, :system, :system)"
        ),
        ids,
    )
    await connection.execute(
        text(
            "INSERT INTO permission_policies "
            "(id, tenant_id, business_key, current_version, created_by, updated_by) VALUES "
            "(:policy, :tenant, 'release-policy', NULL, :system, :system)"
        ),
        ids,
    )
    await connection.execute(
        text(
            "INSERT INTO permission_policy_versions "
            "(tenant_id, policy_id, version, effect, actions, conditions, schema_version, "
            "checksum, created_by) VALUES "
            "(:tenant, :policy, 1, 'allow', '[\"task.read\"]', '{}', 1, :checksum, :system)"
        ),
        {**ids, "checksum": "c" * 64},
    )
    await connection.execute(
        text(
            "UPDATE permission_policies SET current_version = 1 "
            "WHERE tenant_id = :tenant AND id = :policy"
        ),
        ids,
    )
    return ids


@pytest.mark.integration
async def test_controlled_release_import_is_idempotent_and_persists_real_references(
    engines: tuple[AsyncEngine, AsyncEngine],
) -> None:
    migration_engine, application_engine = engines
    async with migration_engine.begin() as connection:
        ids = await seed_release_dependencies(connection)

    context = ActorContext(
        principal_id=ids["owner"],
        actor_type=ActorType.HUMAN,
        authentication_method=AuthenticationMethod.BROWSER_SESSION,
        tenant_id=ids["tenant"],
        membership_id=ids["owner_membership"],
        correlation_id="m2-integration",
        trace_id="d" * 32,
    )
    metadata = MutationMetadata(
        action="employee_release:import_acceptance",
        idempotency_key=f"m2-release-{ids['employee']}",
        request_digest="e" * 64,
        policy_versions=(f"{ids['policy']}:1",),
        reason="controlled M2 fixture",
    )
    store = SqlExecutionFactStore.from_engine(application_engine)
    values = {
        "context": context,
        "employee_id": ids["employee"],
        "release_version": 1,
        "workflow_type": "DigitalEmployeeTaskWorkflow",
        "workflow_build_id": "gridcrew-m2-file-verifier-v1",
        "workflow_contract_version": 1,
        "input_schema": {"type": "object"},
        "output_schema": {"type": "object"},
        "policy_references": (f"{ids['policy']}:1",),
        "dependency_manifest": {"status": "not_applicable"},
        "snapshot": {"employee_id": str(ids["employee"]), "release_version": 1},
        "checksum": "f" * 64,
        "metadata": metadata,
    }

    created = await store.import_acceptance_release(**values)  # type: ignore[arg-type]
    replayed = await store.import_acceptance_release(**values)  # type: ignore[arg-type]

    assert replayed == created
    assert created.policy_references == (f"{ids['policy']}:1",)
    async with migration_engine.connect() as connection:
        assert (
            await connection.scalar(
                text(
                    "SELECT count(*) FROM employee_release_policy_references "
                    "WHERE tenant_id = :tenant AND employee_release_id = :release"
                ),
                {"tenant": ids["tenant"], "release": created.id},
            )
            == 1
        )
        assert (
            await connection.scalar(
                text(
                    "SELECT count(*) FROM audit_events WHERE tenant_id = :tenant "
                    "AND object_type = 'employee_release' AND object_id = :release"
                ),
                {"tenant": ids["tenant"], "release": created.id},
            )
            == 1
        )


@pytest.mark.integration
async def test_release_tenant_scope_immutability_and_application_privileges(
    engines: tuple[AsyncEngine, AsyncEngine],
) -> None:
    migration_engine, _ = engines
    async with migration_engine.connect() as connection:
        transaction = await connection.begin()
        ids = await seed_release_dependencies(connection)
        release_id = uuid4()
        await connection.execute(
            text(
                "INSERT INTO employee_releases "
                "(id, tenant_id, digital_employee_id, release_version, workflow_type, "
                "workflow_build_id, workflow_contract_version, input_schema, output_schema, "
                "dependency_manifest, snapshot, checksum, source_kind, status, imported_by) "
                "VALUES (:release, :tenant, :employee, 1, 'DigitalEmployeeTaskWorkflow', "
                "'gridcrew-m2-file-verifier-v1', 1, '{}', '{}', '{}', '{}', :checksum, "
                "'acceptance_import', 'executable', :owner)"
            ),
            {**ids, "release": release_id, "checksum": "a" * 64},
        )
        with pytest.raises(IntegrityError):
            async with connection.begin_nested():
                await connection.execute(
                    text(
                        "INSERT INTO employee_releases "
                        "(id, tenant_id, digital_employee_id, release_version, workflow_type, "
                        "workflow_build_id, workflow_contract_version, input_schema, "
                        "output_schema, dependency_manifest, snapshot, checksum, source_kind, "
                        "status, imported_by) VALUES "
                        "(:id, :other_tenant, :employee, 2, 'DigitalEmployeeTaskWorkflow', "
                        "'build', 1, '{}', '{}', '{}', '{}', :checksum, 'acceptance_import', "
                        "'executable', :owner)"
                    ),
                    {**ids, "id": uuid4(), "checksum": "a" * 64},
                )
        with pytest.raises(DBAPIError, match="employee release snapshot is immutable"):
            async with connection.begin_nested():
                await connection.execute(
                    text("UPDATE employee_releases SET checksum = :checksum WHERE id = :id"),
                    {"checksum": "b" * 64, "id": release_id},
                )
        await connection.execute(
            text(
                "UPDATE employee_releases SET status = 'revoked', revoked_by = :actor, "
                "revoked_at = CURRENT_TIMESTAMP, revoke_reason = 'fixture revocation' "
                "WHERE id = :id"
            ),
            {"actor": ids["owner"], "id": release_id},
        )
        with pytest.raises(DBAPIError, match="employee release snapshot is immutable"):
            async with connection.begin_nested():
                await connection.execute(
                    text("UPDATE employee_releases SET revoke_reason = 'rewritten' WHERE id = :id"),
                    {"id": release_id},
                )
        await transaction.rollback()

    async with migration_engine.connect() as connection:
        role_exists = await connection.scalar(
            text("SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'gridcrew')")
        )
        if not role_exists:
            pytest.skip("local gridcrew application role is not provisioned")
        protected = {
            "employee_release_policy_references": ("UPDATE", "DELETE"),
            "task_commands": ("UPDATE", "DELETE"),
            "command_receipts": ("UPDATE", "DELETE"),
            "schedule_revisions": ("UPDATE", "DELETE"),
            "execution_timeline_events": ("UPDATE", "DELETE"),
            "compensation_receipts": ("UPDATE", "DELETE"),
        }
        for table_name, privileges in protected.items():
            for privilege in privileges:
                assert (
                    await connection.scalar(
                        text("SELECT has_table_privilege('gridcrew', :table_name, :privilege)"),
                        {"table_name": table_name, "privilege": privilege},
                    )
                    is False
                ), (table_name, privilege)
            assert (
                await connection.scalar(
                    text("SELECT has_table_privilege('gridcrew', :table_name, 'SELECT')"),
                    {"table_name": table_name},
                )
                is True
            )
