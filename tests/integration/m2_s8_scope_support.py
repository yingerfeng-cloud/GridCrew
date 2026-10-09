"""S8 synthetic scope fixtures; all business targets remain real persisted facts.

Only a verified M2 source is accepted. This module neither provisions Docker
resources nor changes execution states to pretend a Workflow completed.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from gridcrew_application import AuthenticationMethod, AuthorizationSubject, policy_checksum
from gridcrew_domain import ActorType
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from scripts.m2_verification_scope import VERIFICATION_PROJECT, isolated_project
from tests.integration.test_m2_s6_migrations import _docker
from tests.integration.test_m2_task_delivery import _database_urls

SCOPE_ACTIONS = (
    "task:create",
    "task:read",
    "task:provide_input",
    "task:cancel",
    "task:recover",
    "execution:read",
    "approval:read",
    "approval:decide",
    "schedule:read",
    "schedule:manage",
    "schedule:enable",
    "schedule:trigger",
    "schedule:backfill",
    "artifact:read",
    "artifact:download",
    "evidence:read",
    "evidence:create",
)


async def require_owned_source() -> tuple[str, str]:
    required = (
        "GRIDCREW_TEST_DATABASE_URL",
        "GRIDCREW_TEST_APP_DATABASE_URL",
        "GRIDCREW_TEST_KEYCLOAK_URL",
        "GRIDCREW_OIDC_CLIENT_SECRET",
        "GRIDCREW_KEYCLOAK_LOCAL_MEMBER_PASSWORD",
        "GRIDCREW_KEYCLOAK_LOCAL_ADMIN_PASSWORD",
        "GRIDCREW_TEST_S3_ENDPOINT",
        "GRIDCREW_TEST_S3_ACCESS_KEY",
        "GRIDCREW_TEST_S3_SECRET_KEY",
        "GRIDCREW_TEST_TEMPORAL_ADDRESS",
        "GRIDCREW_TEMPORAL_NAMESPACE",
        "GRIDCREW_M2_VERIFICATION_PROJECT",
    )
    if any(not os.environ.get(name) for name in required):
        pytest.fail("S8 scope gate requires every owned DB/OIDC/S3/Temporal setting; no skip")
    project = isolated_project()
    if not VERIFICATION_PROJECT.fullmatch(project):
        pytest.fail("S8 scope gate refuses the historical/shared fixture project")
    migration, application = _database_urls()
    source, app = make_url(migration), make_url(application)
    inspected = json.loads(await _docker("inspect", f"{project}-postgres-1"))[0]
    labels = inspected["Config"]["Labels"]
    ports = inspected["NetworkSettings"]["Ports"].get("5432/tcp", [])
    assert labels.get("com.docker.compose.project") == project
    assert labels.get("com.docker.compose.service") == "postgres"
    assert inspected["State"]["Running"] and not inspected["State"]["Paused"]
    assert inspected["State"].get("Health", {}).get("Status") == "healthy"
    assert source.host == app.host == "127.0.0.1"
    assert source.database == app.database and source.database is not None
    assert source.database.startswith("gridcrew_test")
    assert source.port == app.port and len(ports) == 1
    assert ports[0]["HostIp"] == "127.0.0.1" and int(ports[0]["HostPort"]) == source.port
    assert source.username == "gridcrew_migrator" and app.username == "gridcrew"
    return migration, application


def fixture_subject(ids: dict[str, UUID], principal: str = "owner") -> AuthorizationSubject:
    """Fixture setup identity; HTTP subjects below must come from real OIDC."""
    return AuthorizationSubject(
        principal_id=ids[principal],
        actor_type=ActorType.HUMAN,
        authentication_method=AuthenticationMethod.BROWSER_SESSION,
        tenant_id=ids["tenant"],
        source_fingerprint="s8-synthetic-target-fixture",
        correlation_id="s8-synthetic-target-fixture",
        trace_id="8" * 32,
    )


def evidence_payload(workspace: UUID | None, checksum: str) -> dict[str, object]:
    """The same valid declared Evidence shape for positive and negative HTTP cases."""
    return {
        "workspace_id": str(workspace) if workspace is not None else None,
        "source_kind": "s8_scope_acceptance",
        "source": "Synthetic S8 input bytes; not a completed Workflow deliverable",
        "data_time": datetime.now(UTC).isoformat(),
        "checksum": checksum,
    }


async def add_principal(
    connection: AsyncConnection, ids: dict[str, UUID], key: str, *, service: bool = False
) -> None:
    ids[key] = uuid4()
    await connection.execute(
        text(
            "INSERT INTO principals (id, actor_type, status, display_name, version) "
            "VALUES (:id, :type, 'active', 'S8 synthetic scoped subject', 1)"
        ),
        {"id": ids[key], "type": "service" if service else "human"},
    )
    await connection.execute(
        text(
            "INSERT INTO tenant_memberships "
            "(id, tenant_id, principal_id, status, version, created_by, updated_by) "
            "VALUES (:id, :tenant, :principal, 'active', 1, :system, :system)"
        ),
        {"id": uuid4(), "tenant": ids["tenant"], "principal": ids[key], "system": ids["system"]},
    )
    if service:
        await connection.execute(
            text(
                "INSERT INTO service_identities "
                "(id, tenant_id, principal_id, business_key, credential_ref, purpose, "
                "status, version, created_by, updated_by) "
                "VALUES (:id, :tenant, :principal, :subject, 's8:test-only', "
                "'S8 scoped schedule', 'active', 1, :system, :system)"
            ),
            {
                "id": uuid4(),
                "tenant": ids["tenant"],
                "principal": ids[key],
                "subject": str(ids[key]),
                "system": ids["system"],
            },
        )


async def grant_role(
    connection: AsyncConnection,
    ids: dict[str, UUID],
    principal: UUID,
    *,
    scope_type: str,
    conditions: dict[str, object],
    actions: tuple[str, ...] = SCOPE_ACTIONS,
) -> UUID:
    """A valid custom role, not a scoped tenant_admin fixture with implicit grants."""
    role, policy, assignment = uuid4(), uuid4(), uuid4()
    args: dict[str, object] = {
        "role": role,
        "policy": policy,
        "assignment": assignment,
        "tenant": ids["tenant"],
        "principal": principal,
        "system": ids["system"],
        "key": "s8-scope-" + role.hex,
        "scope": scope_type,
        "organization": ids["organization"] if scope_type == "organization" else None,
        "workspace": ids["workspace"] if scope_type == "workspace" else None,
        "actions": json.dumps(actions),
        "conditions": json.dumps(conditions),
        "checksum": policy_checksum(effect="allow", actions=actions, conditions=conditions),
    }
    for sql in (
        "INSERT INTO access_roles "
        "(id, tenant_id, business_key, name, status, version, created_by, updated_by) "
        "VALUES (:role, :tenant, :key, 'S8 scope-only role', 'active', 1, :system, :system)",
        "INSERT INTO permission_policies "
        "(id, tenant_id, business_key, current_version, created_by, updated_by) "
        "VALUES (:policy, :tenant, :key, NULL, :system, :system)",
        "INSERT INTO permission_policy_versions "
        "(tenant_id, policy_id, version, effect, actions, conditions, "
        "schema_version, checksum, created_by) "
        "VALUES (:tenant, :policy, 1, 'allow', CAST(:actions AS jsonb), "
        "CAST(:conditions AS jsonb), 1, :checksum, :system)",
        "UPDATE permission_policies SET current_version = 1 "
        "WHERE id = :policy AND tenant_id = :tenant",
        "INSERT INTO role_policy_bindings "
        "(tenant_id, role_id, policy_id, policy_version, created_by) "
        "VALUES (:tenant, :role, :policy, 1, :system)",
        "INSERT INTO role_assignments "
        "(id, tenant_id, principal_id, role_id, scope_type, organization_id, "
        "workspace_id, status, version, created_by, updated_by) "
        "VALUES (:assignment, :tenant, :principal, :role, :scope, :organization, "
        ":workspace, 'active', 1, :system, :system)",
    ):
        await connection.execute(text(sql), args)
    return assignment


async def clone_source(
    engine: AsyncEngine, original: dict[str, UUID], *, same_organization: bool
) -> dict[str, UUID]:
    """New real release/input references in the same tenant; no execution facts cloned."""
    ids = dict(original)
    for key in ("workspace", "position", "employee", "employee_principal", "release", "artifact"):
        ids[key] = uuid4()
    if not same_organization:
        ids["organization"] = uuid4()
    async with engine.begin() as connection:
        # Whitelisted table names, fixture-generated UUIDs and bound JSON values only.
        async def copy(table: str, key: str, original_id: UUID, changes: dict[str, Any]) -> None:
            assert table in {
                "organizations",
                "workspaces",
                "principals",
                "tenant_memberships",
                "positions",
                "digital_employees",
                "employee_releases",
                "artifacts",
                "artifact_versions",
            }
            assert key in {"id", "principal_id", "artifact_id"}
            await connection.execute(
                text(
                    f"INSERT INTO {table} SELECT (jsonb_populate_record(NULL::{table}, "  # noqa: S608 - fixed table whitelist above
                    f"to_jsonb(s) || CAST(:changes AS jsonb))).* FROM {table} s "
                    f"WHERE {key} = :original"
                ),
                {"original": original_id, "changes": json.dumps(changes, default=str)},
            )

        if not same_organization:
            await copy(
                "organizations",
                "id",
                original["organization"],
                {"id": ids["organization"], "business_key": "s8-org-" + ids["organization"].hex},
            )
        await copy(
            "workspaces",
            "id",
            original["workspace"],
            {
                "id": ids["workspace"],
                "organization_id": ids["organization"],
                "business_key": "s8-ws-" + ids["workspace"].hex,
            },
        )
        await copy(
            "principals", "id", original["employee_principal"], {"id": ids["employee_principal"]}
        )
        await copy(
            "tenant_memberships",
            "principal_id",
            original["employee_principal"],
            {"id": uuid4(), "principal_id": ids["employee_principal"]},
        )
        await copy(
            "positions",
            "id",
            original["position"],
            {
                "id": ids["position"],
                "organization_id": ids["organization"],
                "business_key": "s8-pos-" + ids["position"].hex,
            },
        )
        await copy(
            "digital_employees",
            "id",
            original["employee"],
            {
                "id": ids["employee"],
                "principal_id": ids["employee_principal"],
                "position_id": ids["position"],
                "business_key": "s8-employee-" + ids["employee"].hex,
            },
        )
        snapshot = await connection.scalar(
            text("SELECT snapshot FROM employee_releases WHERE id = :id"),
            {"id": original["release"]},
        )
        assert isinstance(snapshot, dict)
        snapshot = {**snapshot, "employee_id": str(ids["employee"])}
        digest = hashlib.sha256(
            json.dumps(snapshot, ensure_ascii=True, separators=(",", ":"), sort_keys=True).encode()
        ).hexdigest()
        await copy(
            "employee_releases",
            "id",
            original["release"],
            {
                "id": ids["release"],
                "digital_employee_id": ids["employee"],
                "snapshot": snapshot,
                "checksum": digest,
            },
        )
        await connection.execute(
            text(
                "INSERT INTO employee_release_policy_references "
                "(tenant_id, employee_release_id, policy_id, policy_version) "
                "SELECT tenant_id, :release, policy_id, policy_version "
                "FROM employee_release_policy_references "
                "WHERE employee_release_id = :original"
            ),
            {"release": ids["release"], "original": original["release"]},
        )
        await copy(
            "artifacts",
            "id",
            original["artifact"],
            {
                "id": ids["artifact"],
                "workspace_id": ids["workspace"],
                "business_key": "s8-input-" + ids["artifact"].hex,
                "current_version": None,
            },
        )
        await copy(
            "artifact_versions",
            "artifact_id",
            original["artifact"],
            {"artifact_id": ids["artifact"], "object_key": object_key(ids)},
        )
        await connection.execute(
            text("UPDATE artifacts SET current_version = 1 WHERE id = :id"), {"id": ids["artifact"]}
        )
    return ids


def object_key(ids: dict[str, UUID]) -> str:
    return f"test/tenants/{ids['tenant']}/artifacts/{ids['artifact']}/1.txt"


async def business_snapshot(engine: AsyncEngine, tenants: tuple[UUID, ...]) -> dict[str, object]:
    """Exact row contents and counts, including Audit/Outbox, not just final status.

    Authentication access timestamps and security_audit_events are intentionally
    not business facts. No business table is excluded merely because it changes.
    """
    result: dict[str, object] = {}
    async with engine.connect() as connection:
        tables = (
            (
                await connection.execute(
                    text(
                        "SELECT table_name FROM information_schema.columns "
                        "WHERE table_schema = 'public' "
                        "AND column_name = 'tenant_id' ORDER BY table_name"
                    )
                )
            )
            .scalars()
            .all()
        )
        for table in tables:
            if table in {"browser_sessions", "security_audit_events", "oidc_login_transactions"}:
                continue
            assert table.replace("_", "").isalnum()
            rows = (
                (
                    await connection.execute(
                        text(
                            f"SELECT to_jsonb(t)::text FROM {table} t "  # noqa: S608 - server catalog and identifier validation above
                            "WHERE tenant_id = ANY(:tenants) "
                            "ORDER BY to_jsonb(t)::text"
                        ),
                        {"tenants": list(tenants)},
                    )
                )
                .scalars()
                .all()
            )
            result[table] = {
                "count": len(rows),
                "sha256": hashlib.sha256("\n".join(rows).encode()).hexdigest(),
            }
    return result


async def wait_until(query: Any, message: str) -> Any:
    async def poll() -> Any:
        while True:
            result = await query()
            if result:
                return result
            await asyncio.sleep(0.1)

    try:
        return await asyncio.wait_for(poll(), timeout=45)
    except TimeoutError:
        raise AssertionError(message) from None


async def owned_database() -> tuple[str, str, str]:
    """Same guarded bootstrap as existing observation fixtures; a fresh UUID DB."""
    migration, application = await require_owned_source()
    from tests.integration.test_m2_s6_migrations import _sql

    database = "gridcrew_test_s8_scope_" + uuid4().hex
    await _sql(f'CREATE DATABASE "{database}" OWNER gridcrew_migrator')
    await _sql(
        f'REVOKE CONNECT ON DATABASE "{database}" FROM PUBLIC; '
        f'GRANT CONNECT ON DATABASE "{database}" TO gridcrew, gridcrew_migrator'
    )
    await _docker(
        "exec",
        f"{isolated_project()}-postgres-1",
        "psql",
        "-U",
        "postgres",
        "-d",
        database,
        "-v",
        "ON_ERROR_STOP=1",
        "-c",
        "REVOKE CREATE ON SCHEMA public FROM PUBLIC; "
        "GRANT USAGE ON SCHEMA public TO gridcrew; "
        "ALTER DEFAULT PRIVILEGES FOR ROLE gridcrew_migrator IN SCHEMA public "
        "GRANT SELECT, INSERT, UPDATE ON TABLES TO gridcrew",
    )
    print(f"S8 owned empty database: project={isolated_project()} database={database}", flush=True)
    return (
        database,
        make_url(migration).set(database=database).render_as_string(hide_password=False),
        make_url(application).set(database=database).render_as_string(hide_password=False),
    )


def task_payload(ids: dict[str, UUID], checksum: str) -> dict[str, object]:
    return {
        "business_key": "s8-task-" + uuid4().hex,
        "workspace_id": str(ids["workspace"]),
        "employee_release_id": str(ids["release"]),
        "goal": "S8 real scoped file verification",
        "risk_level": "low",
        "artifact_id": str(ids["artifact"]),
        "artifact_version": 1,
        "expected_checksum": checksum,
        "require_approval": False,
        "reason": "S8 independent scope check",
    }


def schedule_payload(ids: dict[str, UUID], checksum: str) -> dict[str, object]:
    task = task_payload(ids, checksum)
    template = {
        key: task[key]
        for key in (
            "goal",
            "risk_level",
            "artifact_id",
            "artifact_version",
            "expected_checksum",
            "require_approval",
        )
    }
    return {
        "business_key": "s8-schedule-" + uuid4().hex,
        "workspace_id": str(ids["workspace"]),
        "employee_release_id": str(ids["release"]),
        "service_principal_id": str(ids["service"]),
        "spec": {
            "timing": {"kind": "interval", "every_seconds": 3600},
            "time_zone": "UTC",
            "overlap_policy": "skip",
            "catchup_window_seconds": 300,
            "max_backfill_occurrences": 2,
            # A real enable prerequisite cannot create unattended occurrences.
            "start_at": (datetime.now(UTC) + timedelta(days=1)).isoformat(),
        },
        "task_template": template,
        "reason": "S8 independent scope check",
    }
