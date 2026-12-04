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
    AuthenticationMethod,
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSubject,
    ResourceNotFound,
    ResourceScope,
    VersionConflict,
    WorkforceService,
    policy_checksum,
)
from gridcrew_domain import ActorType
from gridcrew_persistence import (
    SqlAuthorizationReader,
    SqlSecurityAuditWriter,
    SqlWorkforceStore,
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
        pytest.fail("workforce integration refuses to alter a non-gridcrew_test database")
    if not application_url.rsplit("/", maxsplit=1)[-1].startswith("gridcrew_test"):
        pytest.fail("workforce integration requires a gridcrew_test application database")
    return migration_url, application_url


async def seed_role(
    connection: AsyncConnection,
    *,
    tenant_id: UUID,
    actor_id: UUID,
    principal_id: UUID,
    role_key: str,
    actions: tuple[str, ...],
    scope_type: str = "tenant",
    organization_id: UUID | None = None,
) -> None:
    role_id = uuid4()
    policy_id = uuid4()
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
            "policy_key": f"{role_key}-policy",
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
async def test_workforce_lifecycle_is_versioned_scoped_and_fail_closed(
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
    scoped_reader_id = uuid4()
    owner_a = uuid4()
    owner_b = uuid4()
    tenant_a = uuid4()
    tenant_b = uuid4()
    organization_a = uuid4()
    organization_outside = uuid4()
    try:
        async with fixture_engine.begin() as connection:
            await connection.execute(
                text(
                    "INSERT INTO principals (id, actor_type, status, display_name, version) "
                    "VALUES (:system, 'system', 'active', 'Fixture', 1), "
                    "(:admin, 'human', 'active', 'Admin', 1), "
                    "(:reader, 'human', 'active', 'Scoped reader', 1), "
                    "(:owner_a, 'human', 'active', 'Owner A', 1), "
                    "(:owner_b, 'human', 'active', 'Owner B', 1)"
                ),
                {
                    "system": system_id,
                    "admin": admin_id,
                    "reader": scoped_reader_id,
                    "owner_a": owner_a,
                    "owner_b": owner_b,
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO tenants "
                    "(id, business_key, name, status, version, created_by, updated_by) VALUES "
                    "(:a, 'workforce-a', 'Workforce A', 'active', 1, :system, :system), "
                    "(:b, 'workforce-b', 'Workforce B', 'active', 1, :system, :system)"
                ),
                {"a": tenant_a, "b": tenant_b, "system": system_id},
            )
            for tenant_id, principal_id in (
                (tenant_a, admin_id),
                (tenant_a, scoped_reader_id),
                (tenant_a, owner_a),
                (tenant_b, owner_b),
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
            await seed_role(
                connection,
                tenant_id=tenant_a,
                actor_id=system_id,
                principal_id=admin_id,
                role_key="workforce_admin",
                actions=tuple(sorted(ACTION_CATALOG)),
            )
            await seed_role(
                connection,
                tenant_id=tenant_a,
                actor_id=system_id,
                principal_id=scoped_reader_id,
                role_key="workforce_scoped_reader",
                actions=(Action.POSITION_READ.value, Action.DIGITAL_EMPLOYEE_READ.value),
                scope_type="organization",
                organization_id=organization_a,
            )

        authorization = AuthorizationService(
            SqlAuthorizationReader.from_engine(application_engine),
            SqlSecurityAuditWriter.from_engine(application_engine),
        )
        service = WorkforceService(authorization, SqlWorkforceStore.from_engine(application_engine))
        admin = AuthorizationSubject(
            principal_id=admin_id,
            actor_type=ActorType.HUMAN,
            authentication_method=AuthenticationMethod.BROWSER_SESSION,
            tenant_id=tenant_a,
            source_fingerprint="workforce-admin",
            correlation_id="workforce-integration",
            trace_id="a" * 32,
        )
        scoped_reader = AuthorizationSubject(
            principal_id=scoped_reader_id,
            actor_type=ActorType.HUMAN,
            authentication_method=AuthenticationMethod.BROWSER_SESSION,
            tenant_id=tenant_a,
            source_fingerprint="workforce-reader",
            correlation_id="workforce-integration-reader",
            trace_id="b" * 32,
        )

        template, version_one = await service.create_template(
            admin,
            business_key="dispatcher",
            name="Dispatcher",
            responsibilities=["Monitor the grid", "Coordinate field work"],
            schema_version=1,
            reason="Create dispatcher position template",
            idempotency_key="create-dispatcher-template",
        )
        replayed_template, replayed_version = await service.create_template(
            admin,
            business_key="dispatcher",
            name="Dispatcher",
            responsibilities=["Monitor the grid", "Coordinate field work"],
            schema_version=1,
            reason="Create dispatcher position template",
            idempotency_key="create-dispatcher-template",
        )
        assert (replayed_template, replayed_version) == (template, version_one)
        version_two = await service.create_template_version(
            admin,
            template.id,
            expected_current_version=1,
            name="Senior dispatcher",
            responsibilities=["Monitor the grid", "Authorize field work"],
            schema_version=1,
            reason="Promote the dispatcher template",
            idempotency_key="dispatcher-template-v2",
        )
        assert version_two.version == 2
        assert (await service.list_template_versions(admin, template.id)) == (
            version_one,
            version_two,
        )

        position = await service.create_position(
            admin,
            organization_id=organization_a,
            template_id=template.id,
            template_version=1,
            business_key="dispatch-east",
            reason="Create the east dispatch position",
            idempotency_key="create-position-east",
        )
        assert position.template_version == 1
        replayed_position = await service.create_position(
            admin,
            organization_id=organization_a,
            template_id=template.id,
            template_version=1,
            business_key="dispatch-east",
            reason="Create the east dispatch position",
            idempotency_key="create-position-east",
        )
        assert replayed_position == position
        outside_position = await service.create_position(
            admin,
            organization_id=organization_outside,
            template_id=template.id,
            template_version=2,
            business_key="dispatch-west",
            reason="Create the west dispatch position",
            idempotency_key="create-position-west",
        )

        employee = await service.create_digital_employee(
            admin,
            business_key="dispatcher-east-01",
            display_name="East Dispatcher 01",
            owner_principal_id=owner_a,
            position_id=position.id,
            reason="Create the east digital employee",
            idempotency_key="create-employee-east",
        )
        replayed_employee = await service.create_digital_employee(
            admin,
            business_key="dispatcher-east-01",
            display_name="East Dispatcher 01",
            owner_principal_id=owner_a,
            position_id=position.id,
            reason="Create the east digital employee",
            idempotency_key="create-employee-east",
        )
        assert replayed_employee == employee
        assert employee.active_release_id is None
        outside_employee = await service.create_digital_employee(
            admin,
            business_key="dispatcher-west-01",
            display_name="West Dispatcher 01",
            owner_principal_id=owner_a,
            position_id=outside_position.id,
            reason="Create the west digital employee",
            idempotency_key="create-employee-west",
        )
        with pytest.raises(ResourceNotFound):
            await service.create_digital_employee(
                admin,
                business_key="invalid-owner",
                display_name="Invalid Owner",
                owner_principal_id=owner_b,
                position_id=position.id,
                reason="Reject a cross-tenant owner",
                idempotency_key="invalid-owner",
            )

        visible_positions = await service.list_positions(scoped_reader, limit=10, cursor=None)
        visible_employees = await service.list_digital_employees(
            scoped_reader, limit=10, cursor=None
        )
        assert [item.id for item in visible_positions.items] == [position.id]
        assert [item.id for item in visible_employees.items] == [employee.id]
        assert outside_employee.id not in {item.id for item in visible_employees.items}

        async with fixture_engine.connect() as connection:
            assert (
                await connection.scalar(
                    text(
                        "SELECT count(*) FROM role_assignments "
                        "WHERE tenant_id = :tenant AND principal_id = :principal"
                    ),
                    {"tenant": tenant_a, "principal": employee.principal_id},
                )
                == 0
            )

        async with fixture_engine.begin() as connection:
            await seed_role(
                connection,
                tenant_id=tenant_a,
                actor_id=system_id,
                principal_id=employee.principal_id,
                role_key="digital_employee_reader",
                actions=(Action.POSITION_READ.value,),
            )
        digital_subject = AuthorizationSubject(
            principal_id=employee.principal_id,
            actor_type=ActorType.DIGITAL_EMPLOYEE,
            authentication_method=AuthenticationMethod.SERVICE_BEARER,
            tenant_id=tenant_a,
            source_fingerprint="digital-employee",
            correlation_id="digital-employee-auth",
            trace_id="c" * 32,
        )
        context, decision = await authorization.authorize(
            principal_id=digital_subject.principal_id,
            actor_type=digital_subject.actor_type,
            authentication_method=digital_subject.authentication_method,
            tenant_id=digital_subject.tenant_id,
            request=AuthorizationRequest(
                action=Action.POSITION_READ.value,
                resource_type="position",
                resource_id=position.id,
                scope=ResourceScope(tenant_a, organization_id=organization_a),
            ),
            source_fingerprint=digital_subject.source_fingerprint,
            correlation_id=digital_subject.correlation_id,
            trace_id=digital_subject.trace_id,
        )
        assert context is not None and decision.allowed

        disabled = await service.update_digital_employee(
            admin,
            employee.id,
            expected_version=1,
            owner_principal_id=None,
            position_id=None,
            status="disabled",
            reason="Disable the digital employee",
            idempotency_key="disable-employee-east",
        )
        assert disabled.version == 2
        with pytest.raises(VersionConflict):
            await service.update_digital_employee(
                admin,
                employee.id,
                expected_version=1,
                owner_principal_id=None,
                position_id=None,
                status="active",
                reason="Reject stale reactivation",
                idempotency_key="stale-employee-reactivation",
            )
        context, decision = await authorization.authorize(
            principal_id=digital_subject.principal_id,
            actor_type=digital_subject.actor_type,
            authentication_method=digital_subject.authentication_method,
            tenant_id=digital_subject.tenant_id,
            request=AuthorizationRequest(
                action=Action.POSITION_READ.value,
                resource_type="position",
                resource_id=position.id,
                scope=ResourceScope(tenant_a, organization_id=organization_a),
            ),
            source_fingerprint=digital_subject.source_fingerprint,
            correlation_id=digital_subject.correlation_id,
            trace_id=digital_subject.trace_id,
        )
        assert context is None and not decision.allowed

        async with fixture_engine.connect() as connection:
            principal_row = (
                await connection.execute(
                    text(
                        "SELECT p.actor_type, p.status, tm.status, de.active_release_id "
                        "FROM principals p JOIN tenant_memberships tm ON tm.principal_id = p.id "
                        "JOIN digital_employees de ON de.principal_id = p.id "
                        "WHERE tm.tenant_id = :tenant AND p.id = :principal"
                    ),
                    {"tenant": tenant_a, "principal": employee.principal_id},
                )
            ).one()
            assert tuple(principal_row) == ("digital_employee", "active", "disabled", None)
            assert (
                await connection.scalar(
                    text(
                        "SELECT count(*) FROM audit_events WHERE tenant_id = :tenant "
                        "AND action IN ('position_template:manage', 'position:manage', "
                        "'digital_employee:manage') AND reason IS NOT NULL"
                    ),
                    {"tenant": tenant_a},
                )
                == 7
            )
            assert (
                await connection.scalar(
                    text("SELECT count(*) FROM outbox_events WHERE tenant_id = :tenant"),
                    {"tenant": tenant_a},
                )
                == 7
            )
    finally:
        await application_engine.dispose()
        await fixture_engine.dispose()
