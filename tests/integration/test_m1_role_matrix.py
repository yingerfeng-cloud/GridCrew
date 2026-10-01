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
    BASELINE_ROLE_ACTIONS,
    Action,
    AuthenticationMethod,
    AuthorizationRequest,
    AuthorizationService,
    ResourceScope,
    policy_checksum,
)
from gridcrew_domain import ActorType
from gridcrew_persistence import SqlAuthorizationReader, SqlSecurityAuditWriter
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

ROOT = Path(__file__).resolve().parents[2]


def database_urls() -> tuple[str, str]:
    migration_url = os.environ.get("GRIDCREW_TEST_DATABASE_URL")
    application_url = os.environ.get("GRIDCREW_TEST_APP_DATABASE_URL")
    if not migration_url or not application_url:
        pytest.skip("isolated migration and application database URLs are required")
    if not migration_url.rsplit("/", maxsplit=1)[-1].startswith("gridcrew_test"):
        pytest.fail("role matrix refuses to alter a non-gridcrew_test database")
    if not application_url.rsplit("/", maxsplit=1)[-1].startswith("gridcrew_test"):
        pytest.fail("role matrix requires a gridcrew_test application database")
    return migration_url, application_url


async def seed_baseline_role(
    connection: AsyncConnection,
    *,
    tenant_id: UUID,
    system_id: UUID,
    principal_id: UUID,
    role_key: str,
    scope_type: str,
    organization_id: UUID | None = None,
    workspace_id: UUID | None = None,
) -> None:
    role_id = uuid4()
    policy_id = uuid4()
    actions = BASELINE_ROLE_ACTIONS[role_key]
    checksum = policy_checksum(effect="allow", actions=actions, conditions={})
    await connection.execute(
        text(
            "INSERT INTO access_roles "
            "(id, tenant_id, business_key, name, status, version, created_by, updated_by) "
            "VALUES (:role, :tenant, :key, :name, 'active', 1, :system, :system)"
        ),
        {
            "role": role_id,
            "tenant": tenant_id,
            "key": role_key,
            "name": role_key.replace("_", " ").title(),
            "system": system_id,
        },
    )
    await connection.execute(
        text(
            "INSERT INTO permission_policies "
            "(id, tenant_id, business_key, current_version, created_by, updated_by) "
            "VALUES (:policy, :tenant, :key, NULL, :system, :system)"
        ),
        {
            "policy": policy_id,
            "tenant": tenant_id,
            "key": f"{role_key}-baseline",
            "system": system_id,
        },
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
            "(id, tenant_id, principal_id, role_id, scope_type, organization_id, "
            "workspace_id, status, version, created_by, updated_by) VALUES "
            "(:id, :tenant, :principal, :role, :scope_type, :organization, :workspace, "
            "'active', 1, :system, :system)"
        ),
        {
            "id": uuid4(),
            "tenant": tenant_id,
            "principal": principal_id,
            "role": role_id,
            "scope_type": scope_type,
            "organization": organization_id,
            "workspace": workspace_id,
            "system": system_id,
        },
    )


@pytest.mark.integration
async def test_two_tenant_four_role_authorization_matrix(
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
    member_id = uuid4()
    audit_reader_id = uuid4()
    service_id = uuid4()
    tenant_a = uuid4()
    tenant_b = uuid4()
    organization_a = uuid4()
    organization_outside = uuid4()
    organization_b = uuid4()
    workspace_a = uuid4()
    workspace_outside = uuid4()
    workspace_b = uuid4()
    try:
        async with fixture_engine.begin() as connection:
            await connection.execute(
                text(
                    "INSERT INTO principals (id, actor_type, status, display_name, version) "
                    "VALUES (:system, 'system', 'active', 'Fixture', 1), "
                    "(:admin, 'human', 'active', 'Tenant admin', 1), "
                    "(:member, 'human', 'active', 'Member', 1), "
                    "(:reader, 'human', 'active', 'Audit reader', 1), "
                    "(:service, 'service', 'active', 'Service subject', 1)"
                ),
                {
                    "system": system_id,
                    "admin": admin_id,
                    "member": member_id,
                    "reader": audit_reader_id,
                    "service": service_id,
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO tenants "
                    "(id, business_key, name, status, version, created_by, updated_by) VALUES "
                    "(:a, 'matrix-a', 'Matrix A', 'active', 1, :system, :system), "
                    "(:b, 'matrix-b', 'Matrix B', 'active', 1, :system, :system)"
                ),
                {"a": tenant_a, "b": tenant_b, "system": system_id},
            )
            for principal_id in (admin_id, member_id, audit_reader_id, service_id):
                await connection.execute(
                    text(
                        "INSERT INTO tenant_memberships "
                        "(id, tenant_id, principal_id, status, version, created_by, updated_by) "
                        "VALUES (:id, :tenant, :principal, 'active', 1, :system, :system)"
                    ),
                    {
                        "id": uuid4(),
                        "tenant": tenant_a,
                        "principal": principal_id,
                        "system": system_id,
                    },
                )
            await connection.execute(
                text(
                    "INSERT INTO service_identities "
                    "(id, tenant_id, principal_id, business_key, credential_ref, purpose, "
                    "status, version, created_by, updated_by) VALUES "
                    "(:id, :tenant, :principal, 'matrix-service', 'test://matrix-service', "
                    "'Authorization matrix', 'active', 1, :system, :system)"
                ),
                {
                    "id": uuid4(),
                    "tenant": tenant_a,
                    "principal": service_id,
                    "system": system_id,
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO organizations "
                    "(id, tenant_id, business_key, name, status, version, created_by, updated_by) "
                    "VALUES (:inside, :ta, 'inside', 'Inside', 'active', 1, :system, :system), "
                    "(:outside, :ta, 'outside', 'Outside', 'active', 1, :system, :system), "
                    "(:other_tenant, :tb, 'inside', 'Tenant B', 'active', 1, :system, :system)"
                ),
                {
                    "inside": organization_a,
                    "outside": organization_outside,
                    "other_tenant": organization_b,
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
                    "(:inside, :ta, :organization_a, 'inside', 'Inside', 'active', 1, "
                    ":system, :system), (:outside, :ta, :organization_outside, 'outside', "
                    "'Outside', 'active', 1, :system, :system), "
                    "(:other_tenant, :tb, :organization_b, 'inside', 'Tenant B', 'active', 1, "
                    ":system, :system)"
                ),
                {
                    "inside": workspace_a,
                    "outside": workspace_outside,
                    "other_tenant": workspace_b,
                    "ta": tenant_a,
                    "tb": tenant_b,
                    "organization_a": organization_a,
                    "organization_outside": organization_outside,
                    "organization_b": organization_b,
                    "system": system_id,
                },
            )
            await seed_baseline_role(
                connection,
                tenant_id=tenant_a,
                system_id=system_id,
                principal_id=admin_id,
                role_key="tenant_admin",
                scope_type="tenant",
            )
            await seed_baseline_role(
                connection,
                tenant_id=tenant_a,
                system_id=system_id,
                principal_id=member_id,
                role_key="member",
                scope_type="organization",
                organization_id=organization_a,
            )
            await seed_baseline_role(
                connection,
                tenant_id=tenant_a,
                system_id=system_id,
                principal_id=audit_reader_id,
                role_key="audit_reader",
                scope_type="organization",
                organization_id=organization_a,
            )
            await seed_baseline_role(
                connection,
                tenant_id=tenant_a,
                system_id=system_id,
                principal_id=service_id,
                role_key="service_subject",
                scope_type="workspace",
                workspace_id=workspace_a,
            )

        authorization = AuthorizationService(
            SqlAuthorizationReader.from_engine(application_engine),
            SqlSecurityAuditWriter.from_engine(application_engine),
        )
        subjects = {
            "tenant_admin": (admin_id, ActorType.HUMAN, AuthenticationMethod.BROWSER_SESSION),
            "member": (member_id, ActorType.HUMAN, AuthenticationMethod.BROWSER_SESSION),
            "audit_reader": (
                audit_reader_id,
                ActorType.HUMAN,
                AuthenticationMethod.BROWSER_SESSION,
            ),
            "service_subject": (
                service_id,
                ActorType.SERVICE,
                AuthenticationMethod.SERVICE_BEARER,
            ),
        }
        tenant_scope = ResourceScope(tenant_a)
        organization_scope = ResourceScope(tenant_a, organization_id=organization_a)
        outside_organization_scope = ResourceScope(tenant_a, organization_id=organization_outside)
        workspace_scope = ResourceScope(
            tenant_a, organization_id=organization_a, workspace_id=workspace_a
        )
        outside_workspace_scope = ResourceScope(
            tenant_a,
            organization_id=organization_outside,
            workspace_id=workspace_outside,
        )
        cross_tenant_scope = ResourceScope(
            tenant_b, organization_id=organization_b, workspace_id=workspace_b
        )
        cases = (
            ("tenant_admin", Action.ROLE_MANAGE, "access_role", tenant_a, tenant_scope, True),
            (
                "tenant_admin",
                Action.ORGANIZATION_UPDATE,
                "organization",
                organization_outside,
                outside_organization_scope,
                True,
            ),
            (
                "tenant_admin",
                Action.DIGITAL_EMPLOYEE_MANAGE,
                "digital_employee",
                organization_a,
                organization_scope,
                True,
            ),
            (
                "tenant_admin",
                Action.WORKSPACE_READ,
                "workspace",
                workspace_b,
                cross_tenant_scope,
                False,
            ),
            (
                "member",
                Action.ORGANIZATION_READ,
                "organization",
                organization_a,
                organization_scope,
                True,
            ),
            (
                "member",
                Action.WORKSPACE_READ,
                "workspace",
                workspace_a,
                workspace_scope,
                True,
            ),
            (
                "member",
                Action.POSITION_READ,
                "position",
                organization_a,
                organization_scope,
                True,
            ),
            (
                "member",
                Action.DIGITAL_EMPLOYEE_READ,
                "digital_employee",
                organization_a,
                organization_scope,
                True,
            ),
            (
                "member",
                Action.WORKSPACE_READ,
                "workspace",
                workspace_outside,
                outside_workspace_scope,
                False,
            ),
            (
                "member",
                Action.ORGANIZATION_UPDATE,
                "organization",
                organization_a,
                organization_scope,
                False,
            ),
            (
                "member",
                Action.AUDIT_READ,
                "audit_event",
                uuid4(),
                organization_scope,
                False,
            ),
            (
                "audit_reader",
                Action.AUDIT_READ,
                "audit_event",
                uuid4(),
                workspace_scope,
                True,
            ),
            (
                "audit_reader",
                Action.EVIDENCE_READ,
                "evidence",
                uuid4(),
                workspace_scope,
                True,
            ),
            (
                "audit_reader",
                Action.AUDIT_READ,
                "audit_event",
                uuid4(),
                outside_organization_scope,
                False,
            ),
            (
                "audit_reader",
                Action.ARTIFACT_DOWNLOAD,
                "artifact",
                uuid4(),
                workspace_scope,
                False,
            ),
            (
                "audit_reader",
                Action.WORKSPACE_UPDATE,
                "workspace",
                workspace_a,
                workspace_scope,
                False,
            ),
            (
                "service_subject",
                Action.ARTIFACT_CREATE,
                "artifact",
                workspace_a,
                workspace_scope,
                True,
            ),
            (
                "service_subject",
                Action.EVIDENCE_CREATE,
                "evidence",
                workspace_a,
                workspace_scope,
                True,
            ),
            (
                "service_subject",
                Action.ARTIFACT_CREATE,
                "artifact",
                workspace_outside,
                outside_workspace_scope,
                False,
            ),
            (
                "service_subject",
                Action.IDENTITY_READ,
                "principal",
                service_id,
                tenant_scope,
                False,
            ),
            (
                "service_subject",
                Action.ROLE_ASSIGNMENT_MANAGE,
                "role_assignment",
                service_id,
                workspace_scope,
                False,
            ),
            (
                "service_subject",
                Action.AUDIT_READ,
                "audit_event",
                uuid4(),
                workspace_scope,
                False,
            ),
        )

        denied = 0
        for index, (role_key, action, resource_type, resource_id, scope, expected) in enumerate(
            cases
        ):
            principal_id, actor_type, authentication_method = subjects[role_key]
            context, decision = await authorization.authorize(
                principal_id=principal_id,
                actor_type=actor_type,
                authentication_method=authentication_method,
                tenant_id=tenant_a,
                request=AuthorizationRequest(
                    action=action.value,
                    resource_type=resource_type,
                    resource_id=resource_id,
                    scope=scope,
                ),
                source_fingerprint=f"matrix-{role_key}",
                correlation_id=f"matrix-{index}",
                trace_id=f"{index:032x}",
            )
            assert context is not None, (index, role_key, decision.reason_code)
            assert decision.allowed is expected, (role_key, action, decision.reason_code)
            if not expected:
                denied += 1

        async with fixture_engine.connect() as connection:
            assert (
                await connection.scalar(
                    text(
                        "SELECT count(*) FROM security_audit_events "
                        "WHERE correlation_id LIKE 'matrix-%' AND result = 'denied'"
                    )
                )
                == denied
            )
    finally:
        await application_engine.dispose()
        await fixture_engine.dispose()
