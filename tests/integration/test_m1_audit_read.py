from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from gridcrew_application import (
    ACTION_CATALOG,
    Action,
    AuditService,
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationService,
    AuthorizationSubject,
    PlatformService,
    ResourceNotFound,
    policy_checksum,
)
from gridcrew_domain import ActorType
from gridcrew_persistence import (
    SqlAuditStore,
    SqlAuthorizationReader,
    SqlPlatformStore,
    SqlSecurityAuditWriter,
)
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

ROOT = Path(__file__).resolve().parents[2]


def database_urls() -> tuple[str, str]:
    migration_url = os.environ.get("GRIDCREW_TEST_DATABASE_URL")
    application_url = os.environ.get("GRIDCREW_TEST_APP_DATABASE_URL")
    if not migration_url or not application_url:
        pytest.skip("isolated migration and application database URLs are required")
    if not migration_url.rsplit("/", maxsplit=1)[-1].startswith("gridcrew_test"):
        pytest.fail("audit integration refuses to alter a non-gridcrew_test database")
    if not application_url.rsplit("/", maxsplit=1)[-1].startswith("gridcrew_test"):
        pytest.fail("audit integration requires a gridcrew_test application database")
    return migration_url, application_url


async def seed_role(
    connection: AsyncConnection,
    *,
    tenant_id: UUID,
    actor_id: UUID,
    principal_id: UUID,
    role_key: str,
    actions: tuple[str, ...],
    scope_type: str,
    organization_id: UUID | None = None,
) -> None:
    role_id = uuid4()
    policy_id = uuid4()
    checksum = policy_checksum(effect="allow", actions=actions, conditions={})
    await connection.execute(
        text(
            "INSERT INTO access_roles "
            "(id, tenant_id, business_key, name, status, version, created_by, updated_by) "
            "VALUES (:role, :tenant, :key, :name, 'active', 1, :actor, :actor)"
        ),
        {
            "role": role_id,
            "tenant": tenant_id,
            "key": role_key,
            "name": role_key.replace("_", " ").title(),
            "actor": actor_id,
        },
    )
    await connection.execute(
        text(
            "INSERT INTO permission_policies "
            "(id, tenant_id, business_key, current_version, created_by, updated_by) "
            "VALUES (:policy, :tenant, :key, NULL, :actor, :actor)"
        ),
        {
            "policy": policy_id,
            "tenant": tenant_id,
            "key": f"{role_key}-policy",
            "actor": actor_id,
        },
    )
    await connection.execute(
        text(
            "INSERT INTO permission_policy_versions "
            "(tenant_id, policy_id, version, effect, actions, conditions, schema_version, "
            "checksum, created_by) VALUES "
            "(:tenant, :policy, 1, 'allow', CAST(:actions AS jsonb), '{}'::jsonb, 1, "
            ":checksum, :actor)"
        ),
        {
            "tenant": tenant_id,
            "policy": policy_id,
            "actions": json.dumps(actions),
            "checksum": checksum,
            "actor": actor_id,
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
            "VALUES (:tenant, :role, :policy, 1, :actor)"
        ),
        {
            "tenant": tenant_id,
            "role": role_id,
            "policy": policy_id,
            "actor": actor_id,
        },
    )
    await connection.execute(
        text(
            "INSERT INTO role_assignments "
            "(id, tenant_id, principal_id, role_id, scope_type, organization_id, "
            "workspace_id, status, version, created_by, updated_by) VALUES "
            "(:id, :tenant, :principal, :role, :scope_type, :organization, NULL, "
            "'active', 1, :actor, :actor)"
        ),
        {
            "id": uuid4(),
            "tenant": tenant_id,
            "principal": principal_id,
            "role": role_id,
            "scope_type": scope_type,
            "organization": organization_id,
            "actor": actor_id,
        },
    )


@pytest.mark.integration
async def test_audit_reads_are_tenant_and_resource_scope_limited(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    migration_url, application_url = database_urls()
    monkeypatch.setenv("GRIDCREW_DATABASE_URL", migration_url)
    await asyncio.to_thread(command.downgrade, Config(ROOT / "migrations/alembic.ini"), "base")
    await asyncio.to_thread(command.upgrade, Config(ROOT / "migrations/alembic.ini"), "head")

    fixture_engine = create_async_engine(migration_url)
    application_engine = create_async_engine(application_url)
    system_id = uuid4()
    admin_id = uuid4()
    audit_reader_id = uuid4()
    tenant_b_actor = uuid4()
    tenant_a = uuid4()
    tenant_b = uuid4()
    organization_a = uuid4()
    organization_outside = uuid4()
    workspace_a = uuid4()
    workspace_outside = uuid4()
    tenant_b_event = uuid4()
    try:
        async with fixture_engine.begin() as connection:
            await connection.execute(
                text(
                    "INSERT INTO principals (id, actor_type, status, display_name, version) "
                    "VALUES (:system, 'system', 'active', 'Fixture', 1), "
                    "(:admin, 'human', 'active', 'Admin', 1), "
                    "(:reader, 'human', 'active', 'Audit reader', 1), "
                    "(:tenant_b_actor, 'human', 'active', 'Tenant B actor', 1)"
                ),
                {
                    "system": system_id,
                    "admin": admin_id,
                    "reader": audit_reader_id,
                    "tenant_b_actor": tenant_b_actor,
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO tenants "
                    "(id, business_key, name, status, version, created_by, updated_by) VALUES "
                    "(:a, 'audit-a', 'Audit A', 'active', 1, :system, :system), "
                    "(:b, 'audit-b', 'Audit B', 'active', 1, :system, :system)"
                ),
                {"a": tenant_a, "b": tenant_b, "system": system_id},
            )
            for tenant_id, principal_id in (
                (tenant_a, admin_id),
                (tenant_a, audit_reader_id),
                (tenant_b, tenant_b_actor),
            ):
                await connection.execute(
                    text(
                        "INSERT INTO tenant_memberships "
                        "(id, tenant_id, principal_id, status, version, created_by, updated_by) "
                        "VALUES (:id, :tenant, :principal, 'active', 1, :system, :system)"
                    ),
                    {
                        "id": uuid4(),
                        "tenant": tenant_id,
                        "principal": principal_id,
                        "system": system_id,
                    },
                )
            await connection.execute(
                text(
                    "INSERT INTO organizations "
                    "(id, tenant_id, business_key, name, status, version, created_by, updated_by) "
                    "VALUES (:inside, :tenant, 'inside', 'Inside', 'active', 1, "
                    ":system, :system), (:outside, :tenant, 'outside', 'Outside', 'active', 1, "
                    ":system, :system)"
                ),
                {
                    "inside": organization_a,
                    "outside": organization_outside,
                    "tenant": tenant_a,
                    "system": system_id,
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO workspaces "
                    "(id, tenant_id, organization_id, business_key, name, status, version, "
                    "created_by, updated_by) VALUES "
                    "(:inside, :tenant, :organization_a, 'inside', 'Inside', 'active', 1, "
                    ":system, :system), (:outside, :tenant, :organization_outside, 'outside', "
                    "'Outside', 'active', 1, :system, :system)"
                ),
                {
                    "inside": workspace_a,
                    "outside": workspace_outside,
                    "tenant": tenant_a,
                    "organization_a": organization_a,
                    "organization_outside": organization_outside,
                    "system": system_id,
                },
            )
            await seed_role(
                connection,
                tenant_id=tenant_a,
                actor_id=system_id,
                principal_id=admin_id,
                role_key="audit_admin",
                actions=tuple(sorted(ACTION_CATALOG)),
                scope_type="tenant",
            )
            await seed_role(
                connection,
                tenant_id=tenant_a,
                actor_id=system_id,
                principal_id=audit_reader_id,
                role_key="organization_audit_reader",
                actions=(Action.AUDIT_READ.value,),
                scope_type="organization",
                organization_id=organization_a,
            )
            await connection.execute(
                text(
                    "INSERT INTO audit_events "
                    "(id, tenant_id, organization_id, workspace_id, actor_id, actor_type, "
                    "action, object_type, object_id, before_summary, after_summary, reason, "
                    "result, policy_versions, schema_version, correlation_id, trace_id, "
                    "occurred_at) VALUES (:id, :tenant, NULL, NULL, :actor, 'human', "
                    "'tenant:update', 'tenant', :tenant, NULL, '{}'::jsonb, NULL, 'success', "
                    "'[]'::jsonb, 1, 'tenant-b-event', :trace, CURRENT_TIMESTAMP)"
                ),
                {
                    "id": tenant_b_event,
                    "tenant": tenant_b,
                    "actor": tenant_b_actor,
                    "trace": "d" * 32,
                },
            )

        authorization = AuthorizationService(
            SqlAuthorizationReader.from_engine(application_engine),
            SqlSecurityAuditWriter.from_engine(application_engine),
        )
        platform = PlatformService(authorization, SqlPlatformStore.from_engine(application_engine))
        audit = AuditService(authorization, SqlAuditStore.from_engine(application_engine))
        admin = AuthorizationSubject(
            principal_id=admin_id,
            actor_type=ActorType.HUMAN,
            authentication_method=AuthenticationMethod.BROWSER_SESSION,
            tenant_id=tenant_a,
            source_fingerprint="audit-admin",
            correlation_id="audit-scope-test",
            trace_id="a" * 32,
        )
        reader = AuthorizationSubject(
            principal_id=audit_reader_id,
            actor_type=ActorType.HUMAN,
            authentication_method=AuthenticationMethod.BROWSER_SESSION,
            tenant_id=tenant_a,
            source_fingerprint="audit-reader",
            correlation_id="audit-reader-test",
            trace_id="b" * 32,
        )

        await platform.update_tenant(
            admin,
            tenant_a,
            expected_version=1,
            name="Audit A updated",
            status=None,
            idempotency_key="audit-update-tenant",
        )
        await platform.update_organization(
            admin,
            organization_a,
            expected_version=1,
            name="Inside updated",
            status=None,
            idempotency_key="audit-update-inside-organization",
        )
        await platform.update_organization(
            admin,
            organization_outside,
            expected_version=1,
            name="Outside updated",
            status=None,
            idempotency_key="audit-update-outside-organization",
        )
        await platform.update_workspace(
            admin,
            workspace_a,
            expected_version=1,
            name="Inside workspace updated",
            status=None,
            idempotency_key="audit-update-inside-workspace",
        )

        first_page = await audit.list_events(
            admin,
            actor_id=None,
            action=None,
            object_type=None,
            organization_id=None,
            workspace_id=None,
            occurred_from=None,
            occurred_to=None,
            limit=2,
            cursor=None,
        )
        assert first_page.total == 4
        assert len(first_page.items) == 2
        assert first_page.next_cursor is not None
        second_page = await audit.list_events(
            admin,
            actor_id=None,
            action=None,
            object_type=None,
            organization_id=None,
            workspace_id=None,
            occurred_from=None,
            occurred_to=None,
            limit=2,
            cursor=first_page.next_cursor,
        )
        assert second_page.total == 4
        assert len(second_page.items) == 2
        assert not (
            {item.id for item in first_page.items} & {item.id for item in second_page.items}
        )

        organization_events = await audit.list_events(
            admin,
            actor_id=admin_id,
            action=None,
            object_type=None,
            organization_id=organization_a,
            workspace_id=None,
            occurred_from=None,
            occurred_to=None,
            limit=10,
            cursor=None,
        )
        assert {item.object_type for item in organization_events.items} == {
            "organization",
            "workspace",
        }
        workspace_events = await audit.list_events(
            admin,
            actor_id=None,
            action=None,
            object_type=None,
            organization_id=None,
            workspace_id=workspace_a,
            occurred_from=None,
            occurred_to=None,
            limit=10,
            cursor=None,
        )
        assert [item.object_id for item in workspace_events.items] == [workspace_a]
        action_events = await audit.list_events(
            admin,
            actor_id=None,
            action=Action.ORGANIZATION_UPDATE.value,
            object_type="organization",
            organization_id=None,
            workspace_id=None,
            occurred_from=None,
            occurred_to=None,
            limit=10,
            cursor=None,
        )
        assert action_events.total == 2

        visible = await audit.list_events(
            reader,
            actor_id=None,
            action=None,
            object_type=None,
            organization_id=None,
            workspace_id=None,
            occurred_from=None,
            occurred_to=None,
            limit=10,
            cursor=None,
        )
        assert {item.object_id for item in visible.items} == {organization_a, workspace_a}
        assert visible.total == 2
        workspace_event = next(item for item in visible.items if item.object_id == workspace_a)
        assert (await audit.get_event(reader, workspace_event.id)).workspace_id == workspace_a

        admin_events = first_page.items + second_page.items
        outside_event = next(
            item for item in admin_events if item.object_id == organization_outside
        )
        tenant_event = next(item for item in admin_events if item.object_id == tenant_a)
        with pytest.raises(AuthorizationDenied):
            await audit.get_event(reader, outside_event.id)
        with pytest.raises(AuthorizationDenied):
            await audit.get_event(reader, tenant_event.id)
        with pytest.raises(ResourceNotFound):
            await audit.get_event(admin, tenant_b_event)

        async with fixture_engine.connect() as connection:
            assert (
                await connection.scalar(
                    text(
                        "SELECT count(*) FROM audit_events a JOIN outbox_events o "
                        "ON o.tenant_id = a.tenant_id "
                        "AND o.aggregate_type = a.object_type AND o.aggregate_id = a.object_id "
                        "AND o.occurred_at = a.occurred_at "
                        "AND o.organization_id IS NOT DISTINCT FROM a.organization_id "
                        "AND o.workspace_id IS NOT DISTINCT FROM a.workspace_id "
                        "WHERE a.tenant_id = :tenant"
                    ),
                    {"tenant": tenant_a},
                )
                == 4
            )
    finally:
        await application_engine.dispose()
        await fixture_engine.dispose()
