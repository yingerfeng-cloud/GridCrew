"""Draft API over actual SQL facts; synthetic subjects are not OIDC/browser proof."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID, uuid4

import pytest
from gridcrew_api.registry_catalog import server_deployment_catalog
from gridcrew_application.employee_assembly import AssemblyDraftService
from gridcrew_application.policy import Action
from gridcrew_persistence.employee_assembly import SqlAssemblyDraftStore
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.integration.test_m3_registry_api import Context, actor
from tests.integration.test_m3_registry_api import context as context
from tests.integration.test_m3_runtime_policy_api import policy_context as policy_context

pytestmark = pytest.mark.integration


@pytest.fixture
async def drafts(policy_context: Context) -> AsyncIterator[Context]:
    ctx = policy_context
    actions = (
        Action.EMPLOYEE_ASSEMBLY_READ.value,
        Action.EMPLOYEE_ASSEMBLY_MANAGE.value,
        Action.POSITION_READ.value,
        Action.POLICY_READ.value,
        Action.ARTIFACT_READ.value,
    )
    async with ctx.engine.begin() as connection:
        ctx.actors["draft_admin"], ctx.assignments["draft_admin"] = await actor(
            connection, ctx.ids, actions, principal=ctx.ids["owner"]
        )
        ctx.actors["draft_outside"], ctx.assignments["draft_outside"] = await actor(
            connection, ctx.ids, actions, scope="organization", org=ctx.scopes[1]
        )
        ctx.actors["draft_owner"], ctx.assignments["draft_owner"] = await actor(
            connection,
            ctx.ids,
            actions,
            scope="organization",
            org=ctx.ids["organization"],
            conditions={"resource_owner": "actor"},
        )
        ctx.actors["draft_reader"], ctx.assignments["draft_reader"] = await actor(
            connection, ctx.ids, (Action.EMPLOYEE_ASSEMBLY_READ.value, Action.POSITION_READ.value)
        )
    async with ctx.engine.begin() as connection:
        # Position has no owner property. Grant its read separately from owner-only draft actions.
        _, position_assignment = await actor(
            connection,
            ctx.ids,
            (Action.POSITION_READ.value,),
            scope="organization",
            org=ctx.ids["organization"],
        )
        await connection.execute(
            text("UPDATE role_assignments SET principal_id = :principal WHERE id = :id"),
            {"principal": ctx.actors["draft_owner"].principal_id, "id": position_assignment},
        )
    ctx.selected = ctx.actors["draft_admin"]
    runtime = ctx.app.state.runtime
    runtime.assembly_drafts = AssemblyDraftService(
        runtime.authorization,
        SqlAssemblyDraftStore.from_engine(ctx.engine),
        runtime.registry,
        runtime.runtime_policies,
        server_deployment_catalog(),
    )
    yield ctx


async def facts(ctx: Context) -> str:
    tables = (
        "employee_assembly_drafts",
        "employee_assembly_draft_revisions",
        "employee_releases",
        "employee_release_evaluation_bindings",
        "employee_evaluation_contexts",
        "audit_events",
        "outbox_events",
        "tasks",
        "temporal_dispatch_records",
        "digital_employees",
    )
    values = {}
    async with ctx.engine.connect() as connection:
        for table in tables:
            result = await connection.execute(
                text(
                    f'SELECT row_to_json(t)::text FROM "{table}" t '  # noqa: S608 -- fixed allowlist
                    "WHERE tenant_id = :tenant"
                ),
                {"tenant": ctx.ids["tenant"]},
            )
            values[table] = sorted(result.scalars())
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


async def create(ctx: Context, key: str | None = None) -> dict[str, Any]:
    response = await ctx.client.post(
        f"/api/v1/digital-employees/{ctx.ids['employee']}/assembly-drafts",
        json={"reason": "real draft creation"},
        headers={"Idempotency-Key": key or uuid4().hex},
    )
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    assert response.headers["ETag"] == '"1"'
    return body


async def test_save_resume_immutable_revisions_and_original_replay(drafts: Context) -> None:
    ctx = drafts
    key = uuid4().hex
    initial = await create(ctx, key)
    before = await facts(ctx)
    assert await create(ctx, key) == initial and await facts(ctx) == before
    snapshot = initial["snapshot"]
    assert snapshot["employee"]["employee_id"] == str(ctx.ids["employee"])
    assert snapshot["content"]["skills"] == [] and snapshot["content"]["model_policy"] is None
    path = f"/api/v1/employee-assembly-drafts/{snapshot['draft_id']}"
    content = {
        **snapshot["content"],
        "responsibilities": ["Review synthetic inputs"],
        "prohibited_goals": ["Never write production data"],
    }
    patch = {"content": content, "reason": "save real revision"}
    headers = {"If-Match": "1", "Idempotency-Key": uuid4().hex}
    response = await ctx.client.patch(path, json=patch, headers=headers)
    assert response.status_code == 200, response.text
    saved = response.json()
    assert saved["snapshot"]["revision"] == 2 and response.headers["ETag"] == '"2"'
    after = await facts(ctx)
    replay = await ctx.client.patch(path, json=patch, headers=headers)
    assert replay.status_code == 200 and replay.json() == saved and await facts(ctx) == after
    stale = await ctx.client.patch(
        path, json=patch, headers={**headers, "Idempotency-Key": uuid4().hex}
    )
    assert stale.status_code == 409 and await facts(ctx) == after
    resumed = await ctx.client.get(path)
    assert resumed.status_code == 200 and resumed.json() == saved
    original = await create(ctx, key)
    assert original == initial and await facts(ctx) == after
    async with ctx.engine.begin() as connection:
        records = (
            await connection.execute(
                text(
                    "SELECT revision, snapshot, checksum FROM employee_assembly_draft_revisions "
                    "WHERE tenant_id = :tenant AND draft_id = :id ORDER BY revision"
                ),
                {"tenant": ctx.ids["tenant"], "id": UUID(snapshot["draft_id"])},
            )
        ).all()
        assert (
            len(records) == 2
            and records[0].snapshot == snapshot
            and records[0].checksum == initial["checksum"]
        )
        with pytest.raises(DBAPIError, match="immutable"):
            async with connection.begin_nested():
                await connection.execute(
                    text(
                        "UPDATE employee_assembly_draft_revisions SET snapshot = '{}' "
                        "WHERE tenant_id = :tenant AND draft_id = :id"
                    ),
                    {"tenant": ctx.ids["tenant"], "id": UUID(snapshot["draft_id"])},
                )


async def test_permission_scopes_cursor_and_incomplete_candidate(drafts: Context) -> None:
    ctx = drafts
    first = await create(ctx)
    await create(ctx)
    employee_path = f"/api/v1/digital-employees/{ctx.ids['employee']}/assembly-drafts"
    path = f"/api/v1/employee-assembly-drafts/{first['snapshot']['draft_id']}"
    listed = await ctx.client.get(employee_path, params={"limit": 1})
    assert (
        listed.status_code == 200 and listed.json()["total"] == 2 and listed.json()["next_cursor"]
    )
    cursor = listed.json()["next_cursor"]
    next_page = await ctx.client.get(employee_path, params={"limit": 1, "cursor": cursor})
    assert next_page.status_code == 200 and len(next_page.json()["items"]) == 1
    before = await facts(ctx)
    for who in ("draft_outside", "draft_owner", "other"):
        ctx.selected = ctx.actors[who]
        response = await ctx.client.get(path)
        assert response.status_code == (404 if who == "other" else 403)
        assert await facts(ctx) == before
    ctx.selected = ctx.actors["draft_reader"]
    response = await ctx.client.get(path)
    assert response.status_code == 200
    cursor_reuse = await ctx.client.get(employee_path, params={"cursor": cursor})
    assert cursor_reuse.status_code == 422
    response = await ctx.client.patch(
        path,
        json={"content": first["snapshot"]["content"], "reason": "deny"},
        headers={"If-Match": "1", "Idempotency-Key": uuid4().hex},
    )
    assert response.status_code == 403 and await facts(ctx) == before
    ctx.selected = ctx.actors["draft_admin"]
    response = await ctx.client.post(
        path + "/candidates",
        json={"reason": "not ready"},
        headers={"If-Match": "1", "Idempotency-Key": uuid4().hex},
    )
    assert response.status_code == 422 and await facts(ctx) == before


async def test_concurrent_save_has_one_winner_and_no_lost_update(drafts: Context) -> None:
    ctx = drafts
    initial = await create(ctx)
    path = f"/api/v1/employee-assembly-drafts/{initial['snapshot']['draft_id']}"

    async def save(value: str) -> int:
        response = await ctx.client.patch(
            path,
            json={
                "content": {**initial["snapshot"]["content"], "responsibilities": [value]},
                "reason": "concurrent save",
            },
            headers={"If-Match": "1", "Idempotency-Key": uuid4().hex},
        )
        return response.status_code

    result = await asyncio.gather(save("first"), save("second"))
    assert sorted(result) == [200, 409]
    async with ctx.engine.connect() as connection:
        assert (
            await connection.execute(
                text(
                    "SELECT count(*) FROM employee_assembly_draft_revisions "
                    "WHERE tenant_id = :tenant AND draft_id = :id"
                ),
                {"tenant": ctx.ids["tenant"], "id": UUID(initial["snapshot"]["draft_id"])},
            )
        ).scalar_one() == 2


async def test_real_policy_selection_and_missing_or_cross_scope_ref_reject(drafts: Context) -> None:
    ctx = drafts
    row = await ctx.create("memory-policies", ctx.ids["organization"])
    response = await ctx.client.post(
        f"/api/v1/memory-policies/{row['id']}/versions",
        json={
            "expected_current_version": 0,
            "definition": {"kind": "memory_policy", "name": "task-only"},
            "reason": "pin",
        },
        headers={"If-Match": "1", "Idempotency-Key": uuid4().hex},
    )
    assert response.status_code == 201, response.text
    version = response.json()
    ref = {key: version["snapshot"][key] for key in ("kind", "object_id", "version", "scope")}
    ref.update(checksum=version["checksum"], schema_version=1)
    draft = await create(ctx)
    path = f"/api/v1/employee-assembly-drafts/{draft['snapshot']['draft_id']}"
    content = {**draft["snapshot"]["content"], "memory_policy": ref}
    response = await ctx.client.patch(
        path,
        json={"content": content, "reason": "pin actual policy"},
        headers={"If-Match": "1", "Idempotency-Key": uuid4().hex},
    )
    assert response.status_code == 200, response.text
    before = await facts(ctx)
    for damaged in (
        {**ref, "checksum": "0" * 64},
        {**ref, "object_id": str(uuid4())},
        {**ref, "scope": {**ref["scope"], "organization_id": str(ctx.scopes[1])}},
    ):
        response = await ctx.client.patch(
            path,
            json={"content": {**content, "memory_policy": damaged}, "reason": "reject ref"},
            headers={"If-Match": "2", "Idempotency-Key": uuid4().hex},
        )
        assert response.status_code in (404, 422) and await facts(ctx) == before


async def test_owner_change_and_employee_disable_are_current_guards(drafts: Context) -> None:
    ctx = drafts
    first_owner = ctx.actors["draft_owner"].principal_id
    async with ctx.engine.begin() as connection:
        await connection.execute(
            text(
                "UPDATE digital_employees SET owner_principal_id = :owner, "
                "version = version + 1 WHERE tenant_id = :tenant AND id = :id"
            ),
            {"owner": first_owner, "tenant": ctx.ids["tenant"], "id": ctx.ids["employee"]},
        )
    ctx.selected = ctx.actors["draft_owner"]
    initial = await create(ctx)
    path = f"/api/v1/employee-assembly-drafts/{initial['snapshot']['draft_id']}"
    assert (await ctx.client.get(path)).status_code == 200
    new_owner = ctx.actors["draft_reader"].principal_id
    async with ctx.engine.begin() as connection:
        await connection.execute(
            text(
                "UPDATE digital_employees SET owner_principal_id = :owner, "
                "version = version + 1 WHERE tenant_id = :tenant AND id = :id"
            ),
            {"owner": new_owner, "tenant": ctx.ids["tenant"], "id": ctx.ids["employee"]},
        )
    before = await facts(ctx)
    response = await ctx.client.get(path)
    assert response.status_code == 403 and await facts(ctx) == before
    ctx.selected = ctx.actors["draft_reader"]
    response = await ctx.client.get(path)
    assert response.status_code == 200 and response.json()["current_owner_principal_id"] == str(
        new_owner
    )
    assert response.json()["snapshot"]["employee"]["owner_principal_id"] == str(first_owner)
    ctx.selected = ctx.actors["draft_admin"]
    async with ctx.engine.begin() as connection:
        await connection.execute(
            text(
                "UPDATE digital_employees SET status = 'disabled', "
                "version = version + 1 WHERE tenant_id = :tenant AND id = :id"
            ),
            {"tenant": ctx.ids["tenant"], "id": ctx.ids["employee"]},
        )
    before = await facts(ctx)
    response = await ctx.client.patch(
        path,
        json={"content": initial["snapshot"]["content"], "reason": "disabled"},
        headers={"If-Match": "1", "Idempotency-Key": uuid4().hex},
    )
    assert response.status_code == 422 and await facts(ctx) == before


async def test_all_draft_methods_enforce_authentication_and_mutation_origin(
    drafts: Context,
) -> None:
    from gridcrew_api.app import _platform_subject

    ctx = drafts
    initial = await create(ctx)
    ctx.app.dependency_overrides.pop(_platform_subject)
    employee_path = f"/api/v1/digital-employees/{ctx.ids['employee']}/assembly-drafts"
    draft_path = f"/api/v1/employee-assembly-drafts/{initial['snapshot']['draft_id']}"
    methods = (
        ("POST", employee_path),
        ("GET", employee_path),
        ("GET", draft_path),
        ("PATCH", draft_path),
        ("POST", draft_path + "/candidates"),
    )
    before = await facts(ctx)
    for method, path in methods:
        response = await ctx.client.request(
            method, path, json={}, headers={"Idempotency-Key": uuid4().hex, "If-Match": "1"}
        )
        assert response.status_code == 401, response.text
        assert await facts(ctx) == before
    ctx.client.cookies.set("gridcrew_session", "untrusted")
    try:
        for method, path in methods:
            if method == "GET":
                continue
            response = await ctx.client.request(
                method,
                path,
                json={},
                headers={
                    "Idempotency-Key": uuid4().hex,
                    "If-Match": "1",
                    "Origin": "https://outside.invalid",
                },
            )
            assert response.status_code == 403 and await facts(ctx) == before
    finally:
        ctx.client.cookies.clear()


async def test_draft_body_remains_in_scoped_revision_not_audit_or_outbox(drafts: Context) -> None:
    ctx = drafts
    initial = await create(ctx)
    private_text = "Synthetic scoped responsibility for audit isolation proof"
    path = f"/api/v1/employee-assembly-drafts/{initial['snapshot']['draft_id']}"
    response = await ctx.client.patch(
        path,
        json={
            "content": {**initial["snapshot"]["content"], "responsibilities": [private_text]},
            "reason": "save scoped draft body",
        },
        headers={"If-Match": "1", "Idempotency-Key": uuid4().hex},
    )
    assert response.status_code == 200, response.text
    async with ctx.engine.connect() as connection:
        for table in ("audit_events", "outbox_events"):
            rows = await connection.execute(
                text(
                    f'SELECT row_to_json(t)::text FROM "{table}" t '  # noqa: S608 -- fixed names
                    "WHERE tenant_id = :tenant"
                ),
                {"tenant": ctx.ids["tenant"]},
            )
            assert all(private_text not in row for row in rows.scalars())
        snapshot = await connection.scalar(
            text(
                "SELECT snapshot FROM employee_assembly_draft_revisions "
                "WHERE tenant_id = :tenant AND draft_id = :id AND revision = 2"
            ),
            {"tenant": ctx.ids["tenant"], "id": UUID(initial["snapshot"]["draft_id"])},
        )
        assert private_text in snapshot["content"]["responsibilities"]


async def test_replay_does_not_expose_previous_organization_after_employee_move(
    drafts: Context,
) -> None:
    ctx = drafts
    owner = ctx.actors["draft_owner"].principal_id
    async with ctx.engine.begin() as connection:
        await connection.execute(
            text(
                "UPDATE digital_employees SET owner_principal_id = :owner, "
                "version = version + 1 WHERE tenant_id = :tenant AND id = :id"
            ),
            {"owner": owner, "tenant": ctx.ids["tenant"], "id": ctx.ids["employee"]},
        )
    ctx.selected = ctx.actors["draft_owner"]
    key = uuid4().hex
    initial = await create(ctx, key)
    async with ctx.engine.begin() as connection:
        await connection.execute(
            text(
                "UPDATE positions SET organization_id = :org, version = version + 1 "
                "WHERE tenant_id = :tenant AND id = :position"
            ),
            {**ctx.ids, "org": ctx.scopes[1]},
        )
        await connection.execute(
            text(
                "UPDATE role_assignments SET organization_id = :org, version = version + 1 "
                "WHERE tenant_id = :tenant AND principal_id = :principal "
                "AND scope_type = 'organization'"
            ),
            {"tenant": ctx.ids["tenant"], "principal": owner, "org": ctx.scopes[1]},
        )
    before = await facts(ctx)
    # The actor can write the employee's new organization, but no longer its old draft.
    response = await ctx.client.post(
        f"/api/v1/digital-employees/{ctx.ids['employee']}/assembly-drafts",
        json={"reason": "real draft creation"},
        headers={"Idempotency-Key": key},
    )
    assert response.status_code == 403 and await facts(ctx) == before
    assert str(ctx.scopes[0]) not in response.text
    response = await ctx.client.get(
        f"/api/v1/employee-assembly-drafts/{initial['snapshot']['draft_id']}"
    )
    assert response.status_code == 403 and await facts(ctx) == before
