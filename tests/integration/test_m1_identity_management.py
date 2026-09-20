from __future__ import annotations

import asyncio
import json
import os
from datetime import UTC, datetime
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
    IdentityService,
    ResourceNotFound,
    VersionConflict,
    policy_checksum,
)
from gridcrew_domain import ActorType
from gridcrew_persistence import (
    AuthenticationStore,
    SqlAuthorizationReader,
    SqlIdentityStore,
    SqlSecurityAuditWriter,
)
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

ROOT = Path(__file__).resolve().parents[2]


def database_urls() -> tuple[str, str]:
    migration_url = os.environ.get("GRIDCREW_TEST_DATABASE_URL")
    application_url = os.environ.get("GRIDCREW_TEST_APP_DATABASE_URL")
    if not migration_url or not application_url:
        pytest.skip("isolated migration and application database URLs are required")
    if not migration_url.rsplit("/", maxsplit=1)[-1].startswith("gridcrew_test"):
        pytest.fail("identity integration refuses to alter a non-gridcrew_test database")
    if not application_url.rsplit("/", maxsplit=1)[-1].startswith("gridcrew_test"):
        pytest.fail("identity integration requires a gridcrew_test application database")
    return migration_url, application_url


@pytest.mark.integration
async def test_identity_membership_and_service_management_are_tenant_scoped(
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
    member_a = uuid4()
    member_b = uuid4()
    tenant_a = uuid4()
    tenant_b = uuid4()
    organization_a = uuid4()
    organization_b = uuid4()
    workspace_a = uuid4()
    role_id = uuid4()
    policy_id = uuid4()
    actions = tuple(
        action.value
        for action in (
            Action.IDENTITY_READ,
            Action.IDENTITY_UPDATE,
            Action.ORGANIZATION_MEMBERSHIP_READ,
            Action.ORGANIZATION_MEMBERSHIP_MANAGE,
            Action.WORKSPACE_MEMBERSHIP_READ,
            Action.WORKSPACE_MEMBERSHIP_MANAGE,
            Action.SERVICE_IDENTITY_READ,
            Action.SERVICE_IDENTITY_MANAGE,
        )
    )
    checksum = policy_checksum(effect="allow", actions=actions, conditions={})
    try:
        async with fixture_engine.begin() as connection:
            await connection.execute(
                text(
                    "INSERT INTO principals (id, actor_type, status, display_name, version) "
                    "VALUES (:system, 'system', 'active', 'Fixture', 1), "
                    "(:admin, 'human', 'active', 'Admin A', 1), "
                    "(:member_a, 'human', 'active', 'Member A', 1), "
                    "(:member_b, 'human', 'active', 'Member B', 1)"
                ),
                {
                    "system": system_id,
                    "admin": admin_id,
                    "member_a": member_a,
                    "member_b": member_b,
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO tenants "
                    "(id, business_key, name, status, version, created_by, updated_by) VALUES "
                    "(:a, 'identity-a', 'Identity A', 'active', 1, :system, :system), "
                    "(:b, 'identity-b', 'Identity B', 'active', 1, :system, :system)"
                ),
                {"a": tenant_a, "b": tenant_b, "system": system_id},
            )
            await connection.execute(
                text(
                    "INSERT INTO tenant_memberships "
                    "(id, tenant_id, principal_id, status, version, created_by, updated_by) "
                    "VALUES (:admin_membership, :ta, :admin, 'active', 1, :system, :system), "
                    "(:member_a_membership, :ta, :member_a, 'active', 1, :system, :system), "
                    "(:member_b_membership, :tb, :member_b, 'active', 1, :system, :system)"
                ),
                {
                    "admin_membership": uuid4(),
                    "member_a_membership": uuid4(),
                    "member_b_membership": uuid4(),
                    "ta": tenant_a,
                    "tb": tenant_b,
                    "admin": admin_id,
                    "member_a": member_a,
                    "member_b": member_b,
                    "system": system_id,
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO organizations "
                    "(id, tenant_id, business_key, name, status, version, created_by, updated_by) "
                    "VALUES (:oa, :ta, 'root', 'Root A', 'active', 1, :system, :system), "
                    "(:ob, :tb, 'root', 'Root B', 'active', 1, :system, :system)"
                ),
                {
                    "oa": organization_a,
                    "ob": organization_b,
                    "ta": tenant_a,
                    "tb": tenant_b,
                    "system": system_id,
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO workspaces "
                    "(id, tenant_id, organization_id, business_key, name, status, version, "
                    "created_by, updated_by) VALUES "
                    "(:workspace, :tenant, :organization, 'workspace', 'Workspace', 'active', 1, "
                    ":system, :system)"
                ),
                {
                    "workspace": workspace_a,
                    "tenant": tenant_a,
                    "organization": organization_a,
                    "system": system_id,
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO access_roles "
                    "(id, tenant_id, business_key, name, status, version, created_by, updated_by) "
                    "VALUES (:role, :tenant, 'identity-admin', 'Identity Admin', 'active', 1, "
                    ":system, :system)"
                ),
                {"role": role_id, "tenant": tenant_a, "system": system_id},
            )
            await connection.execute(
                text(
                    "INSERT INTO permission_policies "
                    "(id, tenant_id, business_key, current_version, created_by, updated_by) "
                    "VALUES (:policy, :tenant, 'identity-policy', NULL, :system, :system)"
                ),
                {"policy": policy_id, "tenant": tenant_a, "system": system_id},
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
                    "tenant": tenant_a,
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
                    "(id, tenant_id, principal_id, role_id, scope_type, status, version, "
                    "created_by, updated_by) VALUES "
                    "(:id, :tenant, :principal, :role, 'tenant', 'active', 1, :system, :system)"
                ),
                {
                    "id": uuid4(),
                    "tenant": tenant_a,
                    "principal": admin_id,
                    "role": role_id,
                    "system": system_id,
                },
            )

        authorization = AuthorizationService(
            SqlAuthorizationReader.from_engine(application_engine),
            SqlSecurityAuditWriter.from_engine(application_engine),
        )
        service = IdentityService(authorization, SqlIdentityStore.from_engine(application_engine))
        subject = AuthorizationSubject(
            principal_id=admin_id,
            actor_type=ActorType.HUMAN,
            authentication_method=AuthenticationMethod.BROWSER_SESSION,
            tenant_id=tenant_a,
            source_fingerprint="integration",
            correlation_id="identity-management",
            trace_id="e" * 32,
        )

        principals = await service.list_principals(subject, actor_type=None, limit=10, cursor=None)
        assert {item.id for item in principals.items} == {admin_id, member_a}
        assert principals.total == 2

        with pytest.raises(ResourceNotFound):
            await service.get_principal(subject, member_b)
        with pytest.raises(ResourceNotFound):
            await service.list_organization_memberships(
                subject, organization_b, limit=10, cursor=None
            )

        organization_membership = await service.create_organization_membership(
            subject,
            organization_a,
            principal_id=member_a,
            idempotency_key="organization-member",
        )
        replayed_membership = await service.create_organization_membership(
            subject,
            organization_a,
            principal_id=member_a,
            idempotency_key="organization-member",
        )
        assert replayed_membership == organization_membership
        disabled_membership = await service.update_organization_membership(
            subject,
            organization_a,
            member_a,
            expected_version=1,
            status="disabled",
            idempotency_key="disable-organization-member",
        )
        assert disabled_membership.version == 2
        with pytest.raises(VersionConflict):
            await service.update_organization_membership(
                subject,
                organization_a,
                member_a,
                expected_version=1,
                status="active",
                idempotency_key="stale-organization-member",
            )

        workspace_membership = await service.create_workspace_membership(
            subject,
            workspace_a,
            principal_id=member_a,
            idempotency_key="workspace-member",
        )
        assert workspace_membership.scope_id == workspace_a
        with pytest.raises(ResourceNotFound):
            await service.create_workspace_membership(
                subject,
                workspace_a,
                principal_id=member_b,
                idempotency_key="cross-tenant-member",
            )

        service_identity = await service.create_service_identity(
            subject,
            issuer="http://127.0.0.1:8081/realms/gridcrew-local",
            external_subject="integration-service-subject",
            business_key="integration-service",
            display_name="Integration Service",
            credential_ref="keycloak://clients/integration-service",
            purpose="Integration verification",
            idempotency_key="create-service-identity",
        )
        assert not hasattr(service_identity, "credential_ref")
        authentication = AuthenticationStore.from_engine(application_engine)
        resolved = await authentication.resolve_service_identity(
            issuer="http://127.0.0.1:8081/realms/gridcrew-local",
            subject="integration-service-subject",
            tenant_id=tenant_a,
            now=datetime.now(UTC),
        )
        assert resolved is not None
        assert resolved.principal_id == service_identity.principal_id

        disabled_service = await service.update_service_identity(
            subject,
            service_identity.id,
            expected_version=1,
            purpose=None,
            status="disabled",
            idempotency_key="disable-service-identity",
        )
        assert disabled_service.version == 2
        assert (
            await authentication.resolve_service_identity(
                issuer="http://127.0.0.1:8081/realms/gridcrew-local",
                subject="integration-service-subject",
                tenant_id=tenant_a,
                now=datetime.now(UTC),
            )
            is None
        )

        async with fixture_engine.connect() as connection:
            assert (
                await connection.scalar(
                    text(
                        "SELECT count(*) FROM audit_events "
                        "WHERE tenant_id = :tenant AND action IN "
                        "('organization_membership:manage', 'workspace_membership:manage', "
                        "'service_identity:manage')"
                    ),
                    {"tenant": tenant_a},
                )
                == 5
            )
            persisted_text = await connection.scalar(
                text(
                    "SELECT coalesce(string_agg(payload::text, ' '), '') FROM outbox_events "
                    "WHERE tenant_id = :tenant"
                ),
                {"tenant": tenant_a},
            )
            assert "keycloak://clients/integration-service" not in str(persisted_text)
    finally:
        await application_engine.dispose()
        await fixture_engine.dispose()
