"""Actual policy SQL/API facts; test subjects do not replace native OIDC acceptance."""

from __future__ import annotations

import hashlib
import json
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID, uuid4

import pytest
from gridcrew_application.policy import Action, policy_checksum
from gridcrew_application.runtime_policies import RuntimePolicyService
from gridcrew_persistence.runtime_policies import SqlRuntimePolicyStore
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

from tests.integration.test_m3_registry_api import Context, actor
from tests.integration.test_m3_registry_api import context as context
from tests.integration.test_m3_registry_migrations import owned_runtime_url

pytestmark = pytest.mark.integration
FAMILIES = {
    "model-policies": "model_policy",
    "autonomy-policies": "autonomy_policy",
    "memory-policies": "memory_policy",
    "data-scope-policies": "data_scope_policy",
    "prompt-templates": "prompt",
}
NAMES = ("model_policy", "autonomy_policy", "memory_policy", "data_scope_policy", "prompt_template")
ACTIONS = tuple(f"{name}:{operation}" for name in NAMES for operation in ("read", "manage"))


@pytest.fixture
async def policy_context(context: Context) -> AsyncIterator[Context]:
    async with context.engine.begin() as connection:
        for name, scope, org, workspace, conditions in (
            ("policy_admin", "tenant", None, None, {}),
            ("policy_org", "organization", context.scopes[0], None, {}),
            ("policy_workspace", "workspace", None, context.scopes[2], {}),
            ("policy_owner", "workspace", None, context.scopes[2], {"resource_owner": "actor"}),
        ):
            context.actors[name], context.assignments[name] = await actor(
                connection,
                context.ids,
                (*ACTIONS, Action.POLICY_READ.value, Action.ARTIFACT_READ.value),
                scope=scope,
                org=org,
                workspace=workspace,
                conditions=conditions,
                principal=context.ids["owner"] if name == "policy_admin" else None,
            )
    context.selected = context.actors["policy_admin"]
    context.app.state.runtime.runtime_policies = RuntimePolicyService(
        context.app.state.runtime.authorization, SqlRuntimePolicyStore.from_engine(context.engine)
    )
    yield context


async def facts(ctx: Context) -> str:
    tables = (
        "model_policies",
        "model_policy_versions",
        "autonomy_policies",
        "autonomy_policy_versions",
        "memory_policies",
        "memory_policy_versions",
        "data_scope_policies",
        "data_scope_policy_versions",
        "prompt_templates",
        "prompt_template_versions",
        "data_scope_permission_references",
        "data_scope_workspace_references",
        "audit_events",
        "outbox_events",
        "tasks",
        "temporal_dispatch_records",
        "employee_releases",
    )
    rows = {}
    async with ctx.engine.connect() as connection:
        for table in tables:
            result = await connection.execute(
                text(
                    f'SELECT row_to_json(t)::text FROM "{table}" t '  # noqa: S608 -- fixed table list
                    "WHERE tenant_id = :tenant"
                ),
                {"tenant": ctx.ids["tenant"]},
            )
            rows[table] = sorted(result.scalars())
    return hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()


async def definition(ctx: Context, kind: str) -> dict[str, Any]:
    body: dict[str, Any] = {"kind": kind, "name": "Synthetic policy version"}
    if kind == "prompt":
        body["instructions"] = "仅处理已授权的合成验收文本,缺参时询问,禁止自行调用工具。"
    if kind == "data_scope_policy":
        policy = uuid4()
        checksum = policy_checksum(
            effect="allow", actions=[Action.ARTIFACT_READ.value], conditions={}
        )
        async with ctx.engine.begin() as connection:
            await connection.execute(
                text(
                    "INSERT INTO permission_policies (id, tenant_id, business_key, "
                    "created_by, updated_by) "
                    "VALUES (:id, :tenant, :key, :system, :system)"
                ),
                {**ctx.ids, "id": policy, "key": str(policy)},
            )
            await connection.execute(
                text(
                    "INSERT INTO permission_policy_versions (tenant_id, policy_id, "
                    "version, effect, actions, "
                    "conditions, schema_version, checksum, created_by) VALUES "
                    "(:tenant, :id, 1, 'allow', '[\"artifact:read\"]', "
                    "'{}', 1, :sha, :system)"
                ),
                {**ctx.ids, "id": policy, "sha": checksum},
            )
        body["workspace_ids"] = [str(ctx.scopes[2])]
        body["permission_policies"] = [
            {
                "kind": "permission_policy",
                "object_id": str(policy),
                "version": 1,
                "schema_version": 1,
                "checksum": checksum,
                "scope": {
                    "tenant_id": str(ctx.ids["tenant"]),
                    "organization_id": None,
                    "workspace_id": None,
                },
            }
        ]
    return body


async def test_runtime_role_creates_data_scope_without_updating_permission_versions(
    policy_context: Context,
) -> None:
    ctx = policy_context
    engine = create_async_engine(owned_runtime_url())
    try:
        async with engine.connect() as connection:
            assert await connection.scalar(text("SELECT current_user")) == "gridcrew"
            assert not await connection.scalar(
                text("SELECT has_table_privilege(current_user, :table, 'UPDATE')"),
                {"table": "permission_policy_versions"},
            )
        ctx.app.state.runtime.runtime_policies = RuntimePolicyService(
            ctx.app.state.runtime.authorization, SqlRuntimePolicyStore.from_engine(engine)
        )
        parent = await ctx.create("data-scope-policies")
        value = await definition(ctx, "data_scope_policy")
        response = await ctx.client.post(
            f"/api/v1/data-scope-policies/{parent['id']}/versions",
            json={"expected_current_version": 0, "definition": value, "reason": "runtime role"},
            headers={"If-Match": "1", "Idempotency-Key": uuid4().hex},
        )
        assert response.status_code == 201, response.text
        assert (
            response.json()["snapshot"]["definition"]["permission_policies"]
            == value["permission_policies"]
        )
        async with engine.connect() as connection:
            assert not await connection.scalar(
                text("SELECT has_table_privilege(current_user, :table, 'UPDATE')"),
                {"table": "permission_policy_versions"},
            )
    finally:
        await engine.dispose()


@pytest.mark.parametrize("route", FAMILIES)
async def test_policy_scoped_crud_versions_replay_and_cas(
    policy_context: Context, route: str
) -> None:
    ctx = policy_context
    records = [
        await ctx.create(route, org, workspace)
        for org, workspace in (
            (ctx.scopes[0], ctx.scopes[2]),
            (ctx.scopes[0], ctx.scopes[3]),
            (ctx.scopes[1], ctx.scopes[4]),
        )
    ]
    base = "/api/v1/" + route
    for who, count in (("policy_admin", 3), ("policy_org", 2), ("policy_workspace", 1)):
        ctx.selected = ctx.actors[who]
        response = await ctx.client.get(base)
        assert response.status_code == 200 and response.json()["total"] == count
    ctx.selected = ctx.actors["policy_workspace"]
    before = await facts(ctx)
    for suffix in (
        f"/{records[2]['id']}",
        f"/{records[2]['id']}/versions",
        f"/{records[2]['id']}/versions/1",
    ):
        response = await ctx.client.get(base + suffix)
        assert response.status_code == 403 and await facts(ctx) == before
    ctx.selected = ctx.actors["policy_admin"]
    value = await definition(ctx, FAMILIES[route])
    path = base + f"/{records[0]['id']}/versions"
    payload = {
        "expected_current_version": 0,
        "definition": value,
        "reason": "real policy SQL/API test",
    }
    headers = {"If-Match": "1", "Idempotency-Key": uuid4().hex}
    response = await ctx.client.post(path, json=payload, headers=headers)
    assert response.status_code == 201, response.text
    created = response.json()
    after = await facts(ctx)
    replay = await ctx.client.post(path, json=payload, headers=headers)
    assert replay.status_code == 201 and replay.json() == created and await facts(ctx) == after
    invalid = await ctx.client.post(path, json={**payload, "reason": "different"}, headers=headers)
    assert invalid.status_code == 409 and await facts(ctx) == after
    stale = await ctx.client.post(
        path, json=payload, headers={**headers, "Idempotency-Key": uuid4().hex}
    )
    assert stale.status_code == 409 and await facts(ctx) == after
    read = await ctx.client.get(path + "/1")
    assert read.status_code == 200 and read.json() == created
    listed = await ctx.client.get(path)
    assert listed.status_code == 200 and listed.json()["total"] == 1
    wrong = {
        "expected_current_version": 1,
        "definition": {
            "kind": "memory_policy" if route != "memory-policies" else "model_policy",
            "name": "wrong kind",
        },
        "reason": "wrong",
    }
    denied = await ctx.client.post(
        path, json=wrong, headers={"If-Match": "2", "Idempotency-Key": uuid4().hex}
    )
    assert denied.status_code == 422 and await facts(ctx) == after
    ctx.selected = ctx.actors["other"]
    result = await ctx.client.get(path + "/1")
    assert result.status_code == 404


async def test_data_scope_dependencies_are_real_immutable_fks(policy_context: Context) -> None:
    ctx = policy_context
    row = await ctx.create("data-scope-policies", ctx.scopes[0])
    body = await definition(ctx, "data_scope_policy")
    workspace = uuid4()
    async with ctx.engine.begin() as connection:
        await connection.execute(
            text(
                "INSERT INTO workspaces (id, tenant_id, organization_id, "
                "business_key, name, created_by, updated_by) VALUES (:id, :tenant, :org, :key, "
                "'Dedicated data reference FK fixture', :system, :system)"
            ),
            {**ctx.ids, "id": workspace, "org": ctx.scopes[0], "key": str(workspace)},
        )
    body["workspace_ids"] = [str(workspace)]
    path = f"/api/v1/data-scope-policies/{row['id']}/versions"
    payload = {"expected_current_version": 0, "definition": body, "reason": "FK proof"}
    response = await ctx.client.post(
        path, json=payload, headers={"If-Match": "1", "Idempotency-Key": uuid4().hex}
    )
    assert response.status_code == 201, response.text
    async with ctx.engine.begin() as connection:
        count = (
            await connection.execute(
                text(
                    "SELECT count(*) FROM data_scope_permission_references "
                    "WHERE tenant_id = :tenant AND object_id = :id"
                ),
                {"tenant": ctx.ids["tenant"], "id": UUID(str(row["id"]))},
            )
        ).scalar_one()
        assert count == 1
        with pytest.raises(DBAPIError):
            async with connection.begin_nested():
                await connection.execute(
                    text(
                        "DELETE FROM data_scope_permission_references "
                        "WHERE tenant_id = :tenant AND object_id = :id"
                    ),
                    {"tenant": ctx.ids["tenant"], "id": UUID(str(row["id"]))},
                )
        with pytest.raises(DBAPIError, match="fk_data_scope_workspace_target"):
            async with connection.begin_nested():
                await connection.execute(
                    text("DELETE FROM workspaces WHERE tenant_id = :tenant AND id = :id"),
                    {"tenant": ctx.ids["tenant"], "id": workspace},
                )
    before = await facts(ctx)
    broken = json.loads(json.dumps(body))
    broken["permission_policies"][0]["object_id"] = str(uuid4())
    response = await ctx.client.post(
        path,
        json={**payload, "expected_current_version": 1, "definition": broken},
        headers={"If-Match": "2", "Idempotency-Key": uuid4().hex},
    )
    assert response.status_code == 422 and await facts(ctx) == before


async def test_policy_claims_and_owner_scope_reject_without_business_effect(
    policy_context: Context,
) -> None:
    ctx = policy_context
    row = await ctx.create("model-policies", ctx.scopes[0], ctx.scopes[2])
    ctx.selected = ctx.actors["policy_owner"]
    before = await facts(ctx)
    response = await ctx.client.get(f"/api/v1/model-policies/{row['id']}")
    assert response.status_code == 403 and await facts(ctx) == before
    ctx.selected = ctx.actors["policy_admin"]
    for claim, value in (
        ("calls_enabled", True),
        ("account_verified", True),
        ("api_key", "test-placeholder"),
        ("endpoint", "https://unapproved.invalid"),
    ):
        response = await ctx.client.post(
            f"/api/v1/model-policies/{row['id']}/versions",
            json={
                "expected_current_version": 0,
                "definition": {"kind": "model_policy", "name": "bad", claim: value},
                "reason": "deny",
            },
            headers={"If-Match": "1", "Idempotency-Key": uuid4().hex},
        )
        assert response.status_code == 422 and await facts(ctx) == before


async def test_prompt_body_does_not_escape_to_audit_or_outbox(policy_context: Context) -> None:
    ctx = policy_context
    row = await ctx.create("prompt-templates", ctx.scopes[0], ctx.scopes[2])
    instructions = "Synthetic private prompt body for scoped read proof"
    response = await ctx.client.post(
        f"/api/v1/prompt-templates/{row['id']}/versions",
        json={
            "expected_current_version": 0,
            "definition": {"kind": "prompt", "name": "private", "instructions": instructions},
            "reason": "reference-only receipt",
        },
        headers={"If-Match": "1", "Idempotency-Key": uuid4().hex},
    )
    assert response.status_code == 201, response.text
    async with ctx.engine.connect() as connection:
        for table in ("audit_events", "outbox_events"):
            result = await connection.execute(
                text(
                    f'SELECT row_to_json(t)::text FROM "{table}" t '  # noqa: S608 -- fixed table list
                    "WHERE tenant_id = :tenant"
                ),
                {"tenant": ctx.ids["tenant"]},
            )
            assert all(instructions not in value for value in result.scalars())
        body = (
            await connection.execute(
                text(
                    "SELECT snapshot FROM prompt_template_versions "
                    "WHERE tenant_id = :tenant AND object_id = :id"
                ),
                {"tenant": ctx.ids["tenant"], "id": UUID(str(row["id"]))},
            )
        ).scalar_one()
        assert body["definition"]["instructions"] == instructions


async def test_old_automatic_baseline_cannot_authorize_m3(policy_context: Context) -> None:
    from gridcrew_application.authorization import AuthorizationRequest, ResourceScope

    ctx = policy_context
    async with ctx.engine.begin() as connection:
        subject, assignment = await actor(
            connection, ctx.ids, (Action.MODEL_POLICY_MANAGE.value, Action.ARTIFACT_READ.value)
        )
        target = (
            await connection.execute(
                text(
                    "SELECT a.role_id, b.policy_id FROM role_assignments a "
                    "JOIN role_policy_bindings b ON b.tenant_id = a.tenant_id "
                    "AND b.role_id = a.role_id "
                    "WHERE a.id = :id"
                ),
                {"id": assignment},
            )
        ).one()
        await connection.execute(
            text("UPDATE access_roles SET business_key = 'tenant_admin' WHERE id = :id"),
            {"id": target.role_id},
        )
        await connection.execute(
            text(
                "UPDATE permission_policies SET business_key = 'tenant_admin-baseline' "
                "WHERE id = :id"
            ),
            {"id": target.policy_id},
        )
    authorization = ctx.app.state.runtime.authorization
    for action, allowed in ((Action.MODEL_POLICY_MANAGE, False), (Action.ARTIFACT_READ, True)):
        _, decision = await authorization.authorize(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            request=AuthorizationRequest(
                action.value, "test", ctx.ids["tenant"], ResourceScope(subject.tenant_id)
            ),
            source_fingerprint=subject.source_fingerprint,
            correlation_id="native",
            trace_id="a" * 32,
        )
        assert decision.allowed is allowed


async def test_data_scope_cannot_select_unheld_permissions(policy_context: Context) -> None:
    ctx = policy_context
    row = await ctx.create("data-scope-policies", ctx.scopes[0], ctx.scopes[2])
    body = await definition(ctx, "data_scope_policy")
    permission = uuid4()
    checksum = policy_checksum(effect="allow", actions=[Action.TASK_RECOVER.value], conditions={})
    async with ctx.engine.begin() as connection:
        await connection.execute(
            text(
                "INSERT INTO permission_policies (id, tenant_id, business_key, "
                "created_by, updated_by) VALUES (:id, :tenant, :key, :system, :system)"
            ),
            {**ctx.ids, "id": permission, "key": str(permission)},
        )
        await connection.execute(
            text(
                "INSERT INTO permission_policy_versions (tenant_id, policy_id, "
                "version, effect, actions, conditions, schema_version, checksum, "
                "created_by) VALUES "
                "(:tenant, :id, 1, 'allow', '[\"task:recover\"]', '{}', 1, :sha, :system)"
            ),
            {**ctx.ids, "id": permission, "sha": checksum},
        )
    body["permission_policies"][0].update(object_id=str(permission), checksum=checksum)
    before = await facts(ctx)
    response = await ctx.client.post(
        f"/api/v1/data-scope-policies/{row['id']}/versions",
        json={
            "expected_current_version": 0,
            "definition": body,
            "reason": "reject wider authority",
        },
        headers={"If-Match": "1", "Idempotency-Key": uuid4().hex},
    )
    assert response.status_code == 403 and await facts(ctx) == before


async def test_all_policy_methods_use_authentication_and_post_origin_guard(
    policy_context: Context,
) -> None:
    from gridcrew_api.app import _platform_subject
    from gridcrew_api.runtime_policy_routes import FAMILIES

    ctx = policy_context
    ctx.app.dependency_overrides.pop(_platform_subject)
    before = await facts(ctx)
    for route in FAMILIES.values():
        base = f"/api/v1/{route}"
        object_id = uuid4()
        for method, suffix in (
            ("GET", ""),
            ("POST", ""),
            ("GET", f"/{object_id}"),
            ("GET", f"/{object_id}/versions"),
            ("POST", f"/{object_id}/versions"),
            ("GET", f"/{object_id}/versions/1"),
        ):
            response = await ctx.client.request(
                method,
                base + suffix,
                json={},
                headers={"Idempotency-Key": uuid4().hex, "If-Match": "1"},
            )
            assert response.status_code == 401, response.text
            assert await facts(ctx) == before
        ctx.client.cookies.set("gridcrew_session", "untrusted")
        response = await ctx.client.post(
            base,
            json={},
            headers={"Idempotency-Key": uuid4().hex, "Origin": "https://outside.invalid"},
        )
        assert response.status_code == 403 and await facts(ctx) == before
        ctx.client.cookies.clear()
