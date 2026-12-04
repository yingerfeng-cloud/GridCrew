from __future__ import annotations

import asyncio
import base64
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
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSubject,
    InvalidCursor,
    PlatformService,
    ResourceNotFound,
    ResourceScope,
    policy_checksum,
)
from gridcrew_domain import ActorType
from gridcrew_persistence import SqlAuthorizationReader, SqlPlatformStore, SqlSecurityAuditWriter
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

ROOT = Path(__file__).resolve().parents[2]


def database_urls() -> tuple[str, str]:
    migration_url = os.environ.get("GRIDCREW_TEST_DATABASE_URL")
    application_url = os.environ.get("GRIDCREW_TEST_APP_DATABASE_URL")
    if not migration_url or not application_url:
        pytest.skip("isolated migration and application database URLs are required")
    if not migration_url.rsplit("/", maxsplit=1)[-1].startswith("gridcrew_test"):
        pytest.fail("authorization integration refuses to alter a non-gridcrew_test database")
    if not application_url.rsplit("/", maxsplit=1)[-1].startswith("gridcrew_test"):
        pytest.fail("authorization integration requires a gridcrew_test application database")
    return migration_url, application_url


@pytest.mark.integration
async def test_authorization_snapshot_and_denial_audit_are_tenant_scoped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    migration_url, application_url = database_urls()
    monkeypatch.setenv("GRIDCREW_DATABASE_URL", migration_url)
    await asyncio.to_thread(command.downgrade, Config(ROOT / "migrations/alembic.ini"), "base")
    await asyncio.to_thread(command.upgrade, Config(ROOT / "migrations/alembic.ini"), "head")

    fixture_engine = create_async_engine(migration_url)
    application_engine = create_async_engine(application_url)
    system_id = uuid4()
    principal_a = uuid4()
    principal_b = uuid4()
    tenant_a = uuid4()
    tenant_b = uuid4()
    membership_a = uuid4()
    membership_b = uuid4()
    organization_a = uuid4()
    organization_a_other = uuid4()
    organization_b = uuid4()
    workspace_a = uuid4()
    workspace_a_other = uuid4()
    workspace_b = uuid4()
    role_id = uuid4()
    policy_id = uuid4()
    actions = (Action.WORKSPACE_READ.value,)
    conditions = {"organization": "assignment"}
    checksum = policy_checksum(effect="allow", actions=actions, conditions=conditions)
    try:
        async with fixture_engine.begin() as connection:
            await connection.execute(
                text(
                    "INSERT INTO principals (id, actor_type, status, display_name, version) "
                    "VALUES (:system, 'system', 'active', 'Fixture', 1), "
                    "(:a, 'human', 'active', 'Actor A', 1), "
                    "(:b, 'human', 'active', 'Actor B', 1)"
                ),
                {"system": system_id, "a": principal_a, "b": principal_b},
            )
            await connection.execute(
                text(
                    "INSERT INTO tenants "
                    "(id, business_key, name, status, version, created_by, updated_by) VALUES "
                    "(:a, :key_a, 'Tenant A', 'active', 1, :system, :system), "
                    "(:b, :key_b, 'Tenant B', 'active', 1, :system, :system)"
                ),
                {
                    "a": tenant_a,
                    "b": tenant_b,
                    "key_a": f"tenant-{tenant_a}",
                    "key_b": f"tenant-{tenant_b}",
                    "system": system_id,
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO tenant_memberships "
                    "(id, tenant_id, principal_id, status, version, created_by, updated_by) "
                    "VALUES (:ma, :ta, :pa, 'active', 1, :system, :system), "
                    "(:mb, :tb, :pb, 'active', 1, :system, :system)"
                ),
                {
                    "ma": membership_a,
                    "ta": tenant_a,
                    "pa": principal_a,
                    "mb": membership_b,
                    "tb": tenant_b,
                    "pb": principal_b,
                    "system": system_id,
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO organizations "
                    "(id, tenant_id, business_key, name, status, version, created_by, updated_by) "
                    "VALUES (:oa, :ta, 'root', 'Root A', 'active', 1, :system, :system), "
                    "(:oao, :ta, 'other', 'Other A', 'active', 1, :system, :system), "
                    "(:ob, :tb, 'root', 'Root B', 'active', 1, :system, :system)"
                ),
                {
                    "oa": organization_a,
                    "oao": organization_a_other,
                    "ta": tenant_a,
                    "ob": organization_b,
                    "tb": tenant_b,
                    "system": system_id,
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO workspaces "
                    "(id, tenant_id, organization_id, business_key, name, status, version, "
                    "created_by, updated_by) VALUES "
                    "(:wa, :ta, :oa, 'workspace', 'Workspace A', 'active', 1, :system, :system), "
                    "(:wao, :ta, :oao, 'other', 'Other A', 'active', 1, :system, :system), "
                    "(:wb, :tb, :ob, 'workspace', 'Workspace B', 'active', 1, :system, :system)"
                ),
                {
                    "wa": workspace_a,
                    "wao": workspace_a_other,
                    "ta": tenant_a,
                    "oa": organization_a,
                    "oao": organization_a_other,
                    "wb": workspace_b,
                    "tb": tenant_b,
                    "ob": organization_b,
                    "system": system_id,
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO access_roles "
                    "(id, tenant_id, business_key, name, status, version, created_by, updated_by) "
                    "VALUES (:role, :tenant, 'reader', 'Reader', 'active', 1, :system, :system)"
                ),
                {"role": role_id, "tenant": tenant_a, "system": system_id},
            )
            await connection.execute(
                text(
                    "INSERT INTO permission_policies "
                    "(id, tenant_id, business_key, current_version, created_by, updated_by) "
                    "VALUES (:policy, :tenant, 'reader', NULL, :system, :system)"
                ),
                {"policy": policy_id, "tenant": tenant_a, "system": system_id},
            )
            await connection.execute(
                text(
                    "INSERT INTO permission_policy_versions "
                    "(tenant_id, policy_id, version, effect, actions, conditions, schema_version, "
                    "checksum, created_by) VALUES "
                    "(:tenant, :policy, 1, 'allow', CAST(:actions AS jsonb), "
                    "CAST(:conditions AS jsonb), 1, :checksum, :system)"
                ),
                {
                    "tenant": tenant_a,
                    "policy": policy_id,
                    "actions": json.dumps(actions),
                    "conditions": json.dumps(conditions),
                    "checksum": checksum,
                    "system": system_id,
                },
            )
            await connection.execute(
                text(
                    "UPDATE permission_policies SET current_version = 1 "
                    "WHERE tenant_id = :tenant AND id = :policy"
                ),
                {"tenant": tenant_a, "policy": policy_id},
            )
            await connection.execute(
                text(
                    "INSERT INTO role_policy_bindings "
                    "(tenant_id, role_id, policy_id, policy_version, created_by) "
                    "VALUES (:tenant, :role, :policy, 1, :system)"
                ),
                {
                    "tenant": tenant_a,
                    "role": role_id,
                    "policy": policy_id,
                    "system": system_id,
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO role_assignments "
                    "(id, tenant_id, principal_id, role_id, scope_type, organization_id, "
                    "status, created_by, updated_by) VALUES "
                    "(:id, :tenant, :principal, :role, 'organization', :organization, "
                    "'active', :system, :system)"
                ),
                {
                    "id": uuid4(),
                    "tenant": tenant_a,
                    "principal": principal_a,
                    "role": role_id,
                    "organization": organization_a,
                    "system": system_id,
                },
            )

        authorization = AuthorizationService(
            SqlAuthorizationReader.from_engine(application_engine),
            SqlSecurityAuditWriter.from_engine(application_engine),
        )
        own_context, own_decision = await authorization.authorize(
            principal_id=principal_a,
            actor_type=ActorType.HUMAN,
            authentication_method=AuthenticationMethod.BROWSER_SESSION,
            tenant_id=tenant_a,
            request=AuthorizationRequest(
                action=Action.WORKSPACE_READ.value,
                resource_type="workspace",
                resource_id=workspace_a,
                scope=ResourceScope(
                    tenant_id=tenant_a,
                    organization_id=organization_a,
                    workspace_id=workspace_a,
                ),
            ),
            source_fingerprint="integration",
            correlation_id="allow-request",
            trace_id="a" * 32,
        )
        assert own_context is not None
        assert own_context.membership_id == membership_a
        assert own_context.organization_scope == frozenset({organization_a})
        assert own_context.workspace_scope == frozenset({workspace_a})
        assert own_decision.allowed

        platform = PlatformService(
            authorization,
            SqlPlatformStore.from_engine(application_engine),
        )
        subject = AuthorizationSubject(
            principal_id=principal_a,
            actor_type=ActorType.HUMAN,
            authentication_method=AuthenticationMethod.BROWSER_SESSION,
            tenant_id=tenant_a,
            source_fingerprint="integration",
            correlation_id="authorized-list",
            trace_id="d" * 32,
        )
        page = await platform.list_workspaces(subject, limit=10, cursor=None)
        assert [item.id for item in page.items] == [workspace_a]
        assert page.total == 1
        assert page.next_cursor is None

        cross_tenant_cursor = base64.urlsafe_b64encode(workspace_b.bytes).rstrip(b"=").decode()
        with pytest.raises(InvalidCursor):
            await platform.list_workspaces(subject, limit=10, cursor=cross_tenant_cursor)
        with pytest.raises(ResourceNotFound):
            await platform.get_workspace(subject, workspace_b)

        _, cross_tenant = await authorization.authorize(
            principal_id=principal_a,
            actor_type=ActorType.HUMAN,
            authentication_method=AuthenticationMethod.BROWSER_SESSION,
            tenant_id=tenant_a,
            request=AuthorizationRequest(
                action=Action.WORKSPACE_READ.value,
                resource_type="workspace",
                resource_id=workspace_b,
                scope=ResourceScope(
                    tenant_id=tenant_b,
                    organization_id=organization_b,
                    workspace_id=workspace_b,
                ),
            ),
            source_fingerprint="integration",
            correlation_id="deny-request",
            trace_id="b" * 32,
        )
        assert cross_tenant.allowed is False
        assert cross_tenant.reason_code == "tenant_mismatch"

        no_role_context, no_role = await authorization.authorize(
            principal_id=principal_b,
            actor_type=ActorType.HUMAN,
            authentication_method=AuthenticationMethod.BROWSER_SESSION,
            tenant_id=tenant_b,
            request=AuthorizationRequest(
                action=Action.WORKSPACE_READ.value,
                resource_type="workspace",
                resource_id=workspace_b,
                scope=ResourceScope(
                    tenant_id=tenant_b,
                    organization_id=organization_b,
                    workspace_id=workspace_b,
                ),
            ),
            source_fingerprint="integration",
            correlation_id="default-deny",
            trace_id="c" * 32,
        )
        assert no_role_context is not None
        assert no_role.allowed is False
        assert no_role.reason_code == "no_matching_policy"

        async with fixture_engine.connect() as connection:
            categories = (
                (
                    await connection.execute(
                        text(
                            "SELECT category FROM security_audit_events "
                            "WHERE correlation_id IN ('deny-request', 'default-deny') "
                            "ORDER BY correlation_id"
                        )
                    )
                )
                .scalars()
                .all()
            )
        assert categories == [
            "authorization:no_matching_policy",
            "authorization:tenant_mismatch",
        ]
    finally:
        await application_engine.dispose()
        await fixture_engine.dispose()
        monkeypatch.setenv("GRIDCREW_DATABASE_URL", migration_url)
        await asyncio.to_thread(command.downgrade, Config(ROOT / "migrations/alembic.ini"), "base")
        await asyncio.to_thread(command.upgrade, Config(ROOT / "migrations/alembic.ini"), "head")
