from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from gridcrew_application import (
    Action,
    AuthenticationMethod,
    AuthorizationService,
    AuthorizationSubject,
    IdempotencyConflict,
    PlatformService,
    VersionConflict,
    policy_checksum,
)
from gridcrew_domain import ActorType
from gridcrew_persistence import (
    SqlAuthorizationReader,
    SqlPlatformStore,
    SqlSecurityAuditWriter,
)
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

ROOT = Path(__file__).resolve().parents[2]


def database_urls() -> tuple[str, str]:
    migration_url = os.environ.get("GRIDCREW_TEST_DATABASE_URL")
    application_url = os.environ.get("GRIDCREW_TEST_APP_DATABASE_URL")
    if not migration_url or not application_url:
        pytest.skip("isolated migration and application database URLs are required")
    if not migration_url.rsplit("/", maxsplit=1)[-1].startswith("gridcrew_test"):
        pytest.fail("atomicity integration refuses to alter a non-gridcrew_test database")
    if not application_url.rsplit("/", maxsplit=1)[-1].startswith("gridcrew_test"):
        pytest.fail("atomicity integration requires a gridcrew_test application database")
    return migration_url, application_url


@pytest.mark.integration
async def test_platform_mutations_are_idempotent_audited_and_atomic(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    migration_url, application_url = database_urls()
    monkeypatch.setenv("GRIDCREW_DATABASE_URL", migration_url)
    await asyncio.to_thread(command.downgrade, Config(ROOT / "migrations/alembic.ini"), "base")
    await asyncio.to_thread(command.upgrade, Config(ROOT / "migrations/alembic.ini"), "head")

    fixture_engine = create_async_engine(migration_url)
    application_engine = create_async_engine(application_url)
    system_id = uuid4()
    principal_id = uuid4()
    tenant_id = uuid4()
    membership_id = uuid4()
    role_id = uuid4()
    policy_id = uuid4()
    actions = tuple(
        action.value
        for action in (
            Action.TENANT_READ,
            Action.TENANT_UPDATE,
            Action.ORGANIZATION_READ,
            Action.ORGANIZATION_CREATE,
            Action.ORGANIZATION_UPDATE,
            Action.WORKSPACE_READ,
            Action.WORKSPACE_CREATE,
            Action.WORKSPACE_UPDATE,
        )
    )
    checksum = policy_checksum(effect="allow", actions=actions, conditions={})
    try:
        async with fixture_engine.begin() as connection:
            await connection.execute(
                text(
                    "INSERT INTO principals (id, actor_type, status, display_name, version) "
                    "VALUES (:system, 'system', 'active', 'Fixture', 1), "
                    "(:principal, 'human', 'active', 'Tenant Administrator', 1)"
                ),
                {"system": system_id, "principal": principal_id},
            )
            await connection.execute(
                text(
                    "INSERT INTO tenants "
                    "(id, business_key, name, status, version, created_by, updated_by) "
                    "VALUES (:tenant, 'atomicity', 'Atomicity', 'active', 1, :system, :system)"
                ),
                {"tenant": tenant_id, "system": system_id},
            )
            await connection.execute(
                text(
                    "INSERT INTO tenant_memberships "
                    "(id, tenant_id, principal_id, status, version, created_by, updated_by) "
                    "VALUES (:membership, :tenant, :principal, 'active', 1, :system, :system)"
                ),
                {
                    "membership": membership_id,
                    "tenant": tenant_id,
                    "principal": principal_id,
                    "system": system_id,
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO access_roles "
                    "(id, tenant_id, business_key, name, status, version, created_by, updated_by) "
                    "VALUES (:role, :tenant, 'atomicity-admin', 'Atomicity Admin', 'active', 1, "
                    ":system, :system)"
                ),
                {"role": role_id, "tenant": tenant_id, "system": system_id},
            )
            await connection.execute(
                text(
                    "INSERT INTO permission_policies "
                    "(id, tenant_id, business_key, current_version, created_by, updated_by) "
                    "VALUES (:policy, :tenant, 'atomicity-policy', NULL, :system, :system)"
                ),
                {"policy": policy_id, "tenant": tenant_id, "system": system_id},
            )
            await connection.execute(
                text(
                    "INSERT INTO permission_policy_versions "
                    "(tenant_id, policy_id, version, effect, actions, conditions, schema_version, "
                    "checksum, created_by) VALUES "
                    "(:tenant, :policy, 1, 'allow', CAST(:actions AS jsonb), '{}'::jsonb, 1, "
                    ":checksum, :system)"
                ),
                {
                    "tenant": tenant_id,
                    "policy": policy_id,
                    "actions": json.dumps(actions),
                    "checksum": checksum,
                    "system": system_id,
                },
            )
            await connection.execute(
                text(
                    "UPDATE permission_policies SET current_version = 1 "
                    "WHERE tenant_id = :tenant AND id = :policy"
                ),
                {"tenant": tenant_id, "policy": policy_id},
            )
            await connection.execute(
                text(
                    "INSERT INTO role_policy_bindings "
                    "(tenant_id, role_id, policy_id, policy_version, created_by) "
                    "VALUES (:tenant, :role, :policy, 1, :system)"
                ),
                {
                    "tenant": tenant_id,
                    "role": role_id,
                    "policy": policy_id,
                    "system": system_id,
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO role_assignments "
                    "(id, tenant_id, principal_id, role_id, scope_type, status, "
                    "created_by, updated_by) VALUES "
                    "(:id, :tenant, :principal, :role, 'tenant', 'active', :system, :system)"
                ),
                {
                    "id": uuid4(),
                    "tenant": tenant_id,
                    "principal": principal_id,
                    "role": role_id,
                    "system": system_id,
                },
            )

        authorization = AuthorizationService(
            SqlAuthorizationReader.from_engine(application_engine),
            SqlSecurityAuditWriter.from_engine(application_engine),
        )
        service = PlatformService(
            authorization,
            SqlPlatformStore.from_engine(application_engine),
        )
        subject = AuthorizationSubject(
            principal_id=principal_id,
            actor_type=ActorType.HUMAN,
            authentication_method=AuthenticationMethod.BROWSER_SESSION,
            tenant_id=tenant_id,
            source_fingerprint="integration",
            correlation_id="atomicity",
            trace_id="a" * 32,
        )

        organization = await service.create_organization(
            subject,
            business_key="operations",
            name="Operations",
            parent_id=None,
            idempotency_key="create-operations",
        )
        replayed_organization = await service.create_organization(
            subject,
            business_key="operations",
            name="Operations",
            parent_id=None,
            idempotency_key="create-operations",
        )
        assert replayed_organization == organization

        with pytest.raises(IdempotencyConflict):
            await service.create_organization(
                subject,
                business_key="operations-elsewhere",
                name="Different payload",
                parent_id=None,
                idempotency_key="create-operations",
            )

        concurrent_results = await asyncio.gather(
            service.create_organization(
                subject,
                business_key="concurrent",
                name="Concurrent",
                parent_id=None,
                idempotency_key="concurrent-create",
            ),
            service.create_organization(
                subject,
                business_key="concurrent",
                name="Concurrent",
                parent_id=None,
                idempotency_key="concurrent-create",
            ),
        )
        assert concurrent_results[0] == concurrent_results[1]

        workspace = await service.create_workspace(
            subject,
            organization_id=organization.id,
            business_key="control-room",
            name="Control Room",
            idempotency_key="create-control-room",
        )
        assert workspace.organization_id == organization.id

        updated_tenant = await service.update_tenant(
            subject,
            tenant_id,
            expected_version=1,
            name="Atomicity Updated",
            status=None,
            idempotency_key="update-tenant",
        )
        assert updated_tenant.version == 2
        replayed_tenant = await service.update_tenant(
            subject,
            tenant_id,
            expected_version=1,
            name="Atomicity Updated",
            status=None,
            idempotency_key="update-tenant",
        )
        assert replayed_tenant == updated_tenant

        with pytest.raises(VersionConflict):
            await service.update_tenant(
                subject,
                tenant_id,
                expected_version=1,
                name="Stale Update",
                status=None,
                idempotency_key="stale-update",
            )

        def fail_after_fact(stage: str) -> None:
            if stage == "after_fact":
                raise RuntimeError("injected failure after fact write")

        failing_service = PlatformService(
            authorization,
            SqlPlatformStore(
                async_sessionmaker(application_engine, expire_on_commit=False),
                failure_injector=fail_after_fact,
            ),
        )
        with pytest.raises(RuntimeError, match="injected failure"):
            await failing_service.create_organization(
                subject,
                business_key="must-roll-back",
                name="Must Roll Back",
                parent_id=None,
                idempotency_key="rollback-organization",
            )

        async with fixture_engine.connect() as connection:
            assert (
                await connection.scalar(
                    text(
                        "SELECT count(*) FROM organizations "
                        "WHERE tenant_id = :tenant AND business_key = 'operations'"
                    ),
                    {"tenant": tenant_id},
                )
                == 1
            )
            assert (
                await connection.scalar(
                    text(
                        "SELECT count(*) FROM organizations "
                        "WHERE tenant_id = :tenant AND business_key = 'concurrent'"
                    ),
                    {"tenant": tenant_id},
                )
                == 1
            )
            assert (
                await connection.scalar(
                    text(
                        "SELECT count(*) FROM organizations "
                        "WHERE tenant_id = :tenant AND business_key = 'must-roll-back'"
                    ),
                    {"tenant": tenant_id},
                )
                == 0
            )
            audit_rows = (
                await connection.execute(
                    text(
                        "SELECT action, count(*) FROM audit_events "
                        "WHERE tenant_id = :tenant GROUP BY action"
                    ),
                    {"tenant": tenant_id},
                )
            ).all()
            audit_counts: dict[str, int] = {str(row[0]): int(row[1]) for row in audit_rows}
            outbox_rows = (
                await connection.execute(
                    text(
                        "SELECT aggregate_type, count(*) FROM outbox_events "
                        "WHERE tenant_id = :tenant GROUP BY aggregate_type"
                    ),
                    {"tenant": tenant_id},
                )
            ).all()
            outbox_counts: dict[str, int] = {str(row[0]): int(row[1]) for row in outbox_rows}
            outbox_payloads = (
                await connection.execute(
                    text(
                        "SELECT aggregate_id, aggregate_version, payload FROM outbox_events "
                        "WHERE tenant_id = :tenant"
                    ),
                    {"tenant": tenant_id},
                )
            ).all()
            assert all(
                row.payload["aggregate_id"] == str(row.aggregate_id)
                and row.payload["aggregate_version"] == row.aggregate_version
                for row in outbox_payloads
            )
            assert audit_counts == {
                Action.ORGANIZATION_CREATE.value: 2,
                Action.TENANT_UPDATE.value: 1,
                Action.WORKSPACE_CREATE.value: 1,
            }
            assert outbox_counts == {"organization": 2, "tenant": 1, "workspace": 1}
    finally:
        await application_engine.dispose()
        await fixture_engine.dispose()
