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
    AccessControlService,
    Action,
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSubject,
    PolicyReferenceRecord,
    ResourceConflict,
    ResourceNotFound,
    ResourceScope,
    VersionConflict,
    evaluate,
    policy_checksum,
)
from gridcrew_domain import ActorType
from gridcrew_persistence import (
    SqlAccessControlStore,
    SqlAuthorizationReader,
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
        pytest.fail("privilege integration refuses to alter a non-gridcrew_test database")
    if not application_url.rsplit("/", maxsplit=1)[-1].startswith("gridcrew_test"):
        pytest.fail("privilege integration requires a gridcrew_test application database")
    return migration_url, application_url


async def seed_role(
    connection: AsyncConnection,
    *,
    tenant_id: UUID,
    actor_id: UUID,
    role_id: UUID,
    role_key: str,
    policy_id: UUID,
    policy_key: str,
    actions: tuple[str, ...],
) -> None:
    checksum = policy_checksum(effect="allow", actions=actions, conditions={})
    await connection.execute(
        text(
            "INSERT INTO access_roles "
            "(id, tenant_id, business_key, name, status, version, created_by, updated_by) "
            "VALUES (:role, :tenant, :role_key, :name, 'active', 1, :actor, :actor)"
        ),
        {
            "role": role_id,
            "tenant": tenant_id,
            "role_key": role_key,
            "name": role_key.replace("_", " ").title(),
            "actor": actor_id,
        },
    )
    await connection.execute(
        text(
            "INSERT INTO permission_policies "
            "(id, tenant_id, business_key, current_version, created_by, updated_by) "
            "VALUES (:policy, :tenant, :policy_key, NULL, :actor, :actor)"
        ),
        {
            "policy": policy_id,
            "tenant": tenant_id,
            "policy_key": policy_key,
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


@pytest.mark.integration
async def test_role_policy_management_rejects_privilege_escalation(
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
    scoped_grantor_id = uuid4()
    member_id = uuid4()
    tenant_b_member_id = uuid4()
    tenant_a = uuid4()
    tenant_b = uuid4()
    organization_a = uuid4()
    organization_outside = uuid4()
    workspace_a = uuid4()
    workspace_outside = uuid4()
    tenant_admin_role = uuid4()
    tenant_admin_policy = uuid4()
    scoped_role = uuid4()
    scoped_policy = uuid4()
    tenant_b_role = uuid4()
    tenant_b_policy = uuid4()
    try:
        async with fixture_engine.begin() as connection:
            await connection.execute(
                text(
                    "INSERT INTO principals (id, actor_type, status, display_name, version) "
                    "VALUES (:system, 'system', 'active', 'Fixture', 1), "
                    "(:admin, 'human', 'active', 'Admin', 1), "
                    "(:grantor, 'human', 'active', 'Scoped grantor', 1), "
                    "(:member, 'human', 'active', 'Member', 1), "
                    "(:tenant_b_member, 'human', 'active', 'Tenant B member', 1)"
                ),
                {
                    "system": system_id,
                    "admin": admin_id,
                    "grantor": scoped_grantor_id,
                    "member": member_id,
                    "tenant_b_member": tenant_b_member_id,
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO tenants "
                    "(id, business_key, name, status, version, created_by, updated_by) VALUES "
                    "(:a, 'privilege-a', 'Privilege A', 'active', 1, :system, :system), "
                    "(:b, 'privilege-b', 'Privilege B', 'active', 1, :system, :system)"
                ),
                {"a": tenant_a, "b": tenant_b, "system": system_id},
            )
            for tenant_id, principal_id in (
                (tenant_a, admin_id),
                (tenant_a, scoped_grantor_id),
                (tenant_a, member_id),
                (tenant_b, tenant_b_member_id),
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
                    "VALUES (:a, :tenant, 'operations', 'Operations', 'active', 1, "
                    ":system, :system), (:outside, :tenant, 'finance', 'Finance', 'active', 1, "
                    ":system, :system)"
                ),
                {
                    "a": organization_a,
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
                    "(:a, :tenant, :organization_a, 'dispatch', 'Dispatch', 'active', 1, "
                    ":system, :system), "
                    "(:outside, :tenant, :organization_outside, 'billing', 'Billing', "
                    "'active', 1, :system, :system)"
                ),
                {
                    "a": workspace_a,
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
                role_id=tenant_admin_role,
                role_key="tenant_admin",
                policy_id=tenant_admin_policy,
                policy_key="tenant_admin-baseline",
                actions=tuple(sorted(ACTION_CATALOG)),
            )
            await seed_role(
                connection,
                tenant_id=tenant_a,
                actor_id=system_id,
                role_id=scoped_role,
                role_key="scoped_grantor_fixture",
                policy_id=scoped_policy,
                policy_key="scoped-grantor-fixture",
                actions=tuple(
                    sorted(
                        {
                            Action.ROLE_ASSIGNMENT_READ.value,
                            Action.ROLE_ASSIGNMENT_MANAGE.value,
                            Action.WORKSPACE_READ.value,
                        }
                    )
                ),
            )
            await seed_role(
                connection,
                tenant_id=tenant_b,
                actor_id=system_id,
                role_id=tenant_b_role,
                role_key="member",
                policy_id=tenant_b_policy,
                policy_key="member-baseline",
                actions=(Action.WORKSPACE_READ.value,),
            )
            await connection.execute(
                text(
                    "INSERT INTO role_assignments "
                    "(id, tenant_id, principal_id, role_id, scope_type, organization_id, "
                    "workspace_id, status, version, created_by, updated_by) VALUES "
                    "(:admin_assignment, :tenant, :admin, :admin_role, 'tenant', NULL, NULL, "
                    "'active', 1, :system, :system), "
                    "(:grantor_assignment, :tenant, :grantor, :grantor_role, 'organization', "
                    ":organization, NULL, 'active', 1, :system, :system)"
                ),
                {
                    "admin_assignment": uuid4(),
                    "grantor_assignment": uuid4(),
                    "tenant": tenant_a,
                    "admin": admin_id,
                    "admin_role": tenant_admin_role,
                    "grantor": scoped_grantor_id,
                    "grantor_role": scoped_role,
                    "organization": organization_a,
                    "system": system_id,
                },
            )

        authorization = AuthorizationService(
            SqlAuthorizationReader.from_engine(application_engine),
            SqlSecurityAuditWriter.from_engine(application_engine),
        )
        store = SqlAccessControlStore.from_engine(application_engine)
        service = AccessControlService(authorization, store)
        admin = AuthorizationSubject(
            principal_id=admin_id,
            actor_type=ActorType.HUMAN,
            authentication_method=AuthenticationMethod.BROWSER_SESSION,
            tenant_id=tenant_a,
            source_fingerprint="admin-integration",
            correlation_id="privilege-admin",
            trace_id="f" * 32,
        )
        scoped_grantor = AuthorizationSubject(
            principal_id=scoped_grantor_id,
            actor_type=ActorType.HUMAN,
            authentication_method=AuthenticationMethod.BROWSER_SESSION,
            tenant_id=tenant_a,
            source_fingerprint="grantor-integration",
            correlation_id="privilege-grantor",
            trace_id="1" * 32,
        )

        policy, version_one = await service.create_policy(
            admin,
            business_key="workspace-observer",
            effect="allow",
            actions=[Action.WORKSPACE_READ.value],
            conditions={},
            schema_version=1,
            reason="Create the limited observer permission",
            idempotency_key="create-observer-policy",
        )
        replayed_policy, replayed_version = await service.create_policy(
            admin,
            business_key="workspace-observer",
            effect="allow",
            actions=[Action.WORKSPACE_READ.value],
            conditions={},
            schema_version=1,
            reason="Create the limited observer permission",
            idempotency_key="create-observer-policy",
        )
        assert replayed_policy == policy
        assert replayed_version == version_one

        with pytest.raises(AuthorizationDenied):
            await service.create_policy(
                admin,
                business_key="delegating-policy",
                effect="allow",
                actions=[Action.ROLE_ASSIGNMENT_MANAGE.value],
                conditions={},
                schema_version=1,
                reason="Attempt to delegate role administration",
                idempotency_key="create-delegating-policy",
            )

        version_two = await service.create_policy_version(
            admin,
            policy.id,
            expected_current_version=1,
            effect="allow",
            actions=[Action.WORKSPACE_READ.value, Action.ORGANIZATION_READ.value],
            conditions={},
            schema_version=1,
            reason="Add organization metadata read",
            idempotency_key="observer-policy-v2",
        )
        assert version_two.version == 2

        role = await service.create_role(
            admin,
            business_key="workspace_observer",
            name="Workspace observer",
            policy_bindings=(PolicyReferenceRecord(policy.id, version_two.version),),
            reason="Create a non-administrative observer role",
            idempotency_key="create-observer-role",
        )
        replayed_role = await service.create_role(
            admin,
            business_key="workspace_observer",
            name="Workspace observer",
            policy_bindings=(PolicyReferenceRecord(policy.id, version_two.version),),
            reason="Create a non-administrative observer role",
            idempotency_key="create-observer-role",
        )
        assert replayed_role == role

        assignment = await service.create_role_assignment(
            admin,
            principal_id=member_id,
            role_id=role.id,
            scope_type="organization",
            organization_id=organization_a,
            workspace_id=None,
            reason="Grant observation inside Operations",
            idempotency_key="assign-observer",
        )
        replayed_assignment = await service.create_role_assignment(
            admin,
            principal_id=member_id,
            role_id=role.id,
            scope_type="organization",
            organization_id=organization_a,
            workspace_id=None,
            reason="Grant observation inside Operations",
            idempotency_key="assign-observer",
        )
        assert replayed_assignment == assignment

        member_snapshot = await authorization.load_trusted_snapshot(
            principal_id=member_id,
            actor_type=ActorType.HUMAN,
            authentication_method=AuthenticationMethod.BROWSER_SESSION,
            tenant_id=tenant_a,
            source_fingerprint="member-integration",
            correlation_id="member-snapshot",
            trace_id="2" * 32,
        )
        assert member_snapshot is not None
        assert evaluate(
            member_snapshot,
            AuthorizationRequest(
                action=Action.WORKSPACE_READ.value,
                resource_type="workspace",
                resource_id=workspace_a,
                scope=ResourceScope(
                    tenant_a,
                    organization_id=organization_a,
                    workspace_id=workspace_a,
                ),
            ),
        ).allowed
        assert not evaluate(
            member_snapshot,
            AuthorizationRequest(
                action=Action.WORKSPACE_READ.value,
                resource_type="workspace",
                resource_id=workspace_outside,
                scope=ResourceScope(
                    tenant_a,
                    organization_id=organization_outside,
                    workspace_id=workspace_outside,
                ),
            ),
        ).allowed

        with pytest.raises(AuthorizationDenied):
            await service.create_role_assignment(
                scoped_grantor,
                principal_id=member_id,
                role_id=role.id,
                scope_type="tenant",
                organization_id=None,
                workspace_id=None,
                reason="Attempt to widen an organization grant to the tenant",
                idempotency_key="widen-scope",
            )
        with pytest.raises(AuthorizationDenied):
            await service.create_role_assignment(
                admin,
                principal_id=admin_id,
                role_id=role.id,
                scope_type="tenant",
                organization_id=None,
                workspace_id=None,
                reason="Attempt self assignment",
                idempotency_key="self-assign",
            )
        with pytest.raises(AuthorizationDenied):
            await service.create_role_assignment(
                admin,
                principal_id=member_id,
                role_id=tenant_admin_role,
                scope_type="tenant",
                organization_id=None,
                workspace_id=None,
                reason="Attempt peer administrator assignment",
                idempotency_key="peer-admin",
            )
        with pytest.raises(ResourceConflict):
            await service.create_role_assignment(
                admin,
                principal_id=member_id,
                role_id=role.id,
                scope_type="organization",
                organization_id=organization_a,
                workspace_id=None,
                reason="Attempt duplicate effective grant",
                idempotency_key="duplicate-assignment",
            )

        disabled = await service.update_role_assignment(
            admin,
            assignment.id,
            expected_version=1,
            status="disabled",
            reason="Revoke the observer grant",
            idempotency_key="revoke-observer",
        )
        assert disabled.version == 2
        with pytest.raises(VersionConflict):
            await service.update_role_assignment(
                admin,
                assignment.id,
                expected_version=1,
                status="active",
                reason="Attempt a stale restore",
                idempotency_key="stale-observer-restore",
            )
        with pytest.raises(ResourceNotFound):
            await service.get_policy(admin, tenant_b_policy)

        member_after_revoke = await authorization.load_trusted_snapshot(
            principal_id=member_id,
            actor_type=ActorType.HUMAN,
            authentication_method=AuthenticationMethod.BROWSER_SESSION,
            tenant_id=tenant_a,
            source_fingerprint="member-integration",
            correlation_id="member-after-revoke",
            trace_id="3" * 32,
        )
        assert member_after_revoke is not None
        assert not evaluate(
            member_after_revoke,
            AuthorizationRequest(
                action=Action.WORKSPACE_READ.value,
                resource_type="workspace",
                resource_id=workspace_a,
                scope=ResourceScope(
                    tenant_a,
                    organization_id=organization_a,
                    workspace_id=workspace_a,
                ),
            ),
        ).allowed

        async with fixture_engine.connect() as connection:
            successful_changes = await connection.scalar(
                text("SELECT count(*) FROM audit_events WHERE tenant_id = :tenant"),
                {"tenant": tenant_a},
            )
            outbox_changes = await connection.scalar(
                text("SELECT count(*) FROM outbox_events WHERE tenant_id = :tenant"),
                {"tenant": tenant_a},
            )
            denial_count = await connection.scalar(
                text("SELECT count(*) FROM security_audit_events"),
            )
            reasons = (
                (
                    await connection.execute(
                        text(
                            "SELECT reason FROM audit_events WHERE tenant_id = :tenant "
                            "ORDER BY occurred_at"
                        ),
                        {"tenant": tenant_a},
                    )
                )
                .scalars()
                .all()
            )
        assert successful_changes == 5
        assert outbox_changes == 5
        assert denial_count is not None and denial_count >= 4
        assert reasons == [
            "Create the limited observer permission",
            "Add organization metadata read",
            "Create a non-administrative observer role",
            "Grant observation inside Operations",
            "Revoke the observer grant",
        ]
    finally:
        await application_engine.dispose()
        await fixture_engine.dispose()
