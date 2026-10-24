"""Actual SQL environment authoring; subjects are fixtures, target health is unverified."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from gridcrew_api.connector_target_configuration import load_connector_targets
from gridcrew_api.registry_catalog import server_deployment_catalog
from gridcrew_application.connector_environments import ConnectorEnvironmentService
from gridcrew_application.connector_targets import ConnectorTarget, ConnectorTargetCatalog
from gridcrew_application.employee_assembly import AssemblyDraftService
from gridcrew_application.policy import Action
from gridcrew_contracts.assembly import AssetVersionContract
from gridcrew_contracts.document_connector import DocumentReadInput, DocumentReadOutput
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_domain.assembly import AssetScope
from gridcrew_persistence.connector_environments import SqlConnectorEnvironmentStore
from gridcrew_persistence.employee_assembly import SqlAssemblyDraftStore
from gridcrew_tool_gateway.document_connector import document_connector_binding
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

from tests.integration.test_m3_assembly_draft_api import create as create_draft
from tests.integration.test_m3_assembly_draft_api import drafts as drafts
from tests.integration.test_m3_knowledge_api import knowledge as knowledge
from tests.integration.test_m3_registry_api import Context, actor
from tests.integration.test_m3_registry_api import context as context
from tests.integration.test_m3_registry_migrations import (
    M3_HEAD,
    owned_runtime_url,
    run_downgrade_guard,
)
from tests.integration.test_m3_runtime_policy_api import policy_context as policy_context

pytestmark = pytest.mark.integration


@pytest.fixture
async def environments(knowledge: Context, tmp_path: Path) -> AsyncIterator[Context]:
    ctx = knowledge
    async with ctx.engine.begin() as connection:
        ctx.actors["env_reader"], ctx.assignments["env_reader"] = await actor(
            connection, ctx.ids, (Action.CONNECTOR_READ.value,)
        )
        ctx.actors["env_manager_no_read"], ctx.assignments["env_manager_no_read"] = await actor(
            connection, ctx.ids, (Action.CONNECTOR_MANAGE.value,)
        )
        ctx.actors["env_owned_reader"], ctx.assignments["env_owned_reader"] = await actor(
            connection,
            ctx.ids,
            (Action.CONNECTOR_READ.value,),
            conditions={"resource_owner": "actor"},
        )
    ctx.selected = ctx.actors["knowledge_admin"]
    runtime = ctx.app.state.runtime
    entries = (
        ConnectorTarget(
            "tenant.v1",
            AssetScope(ctx.ids["tenant"]),
            "http://127.0.0.1:18080",
            "env:GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN",
        ),
        ConnectorTarget(
            "org.v1", AssetScope(ctx.ids["tenant"], ctx.scopes[0]), "http://127.0.0.1:18081"
        ),
        ConnectorTarget(
            "workspace.v1",
            AssetScope(ctx.ids["tenant"], ctx.scopes[0], ctx.scopes[2]),
            "http://127.0.0.1:18082",
        ),
    )
    manifest_path = tmp_path / "targets.json"
    manifest_path.write_text(json.dumps({"targets": [entry.payload() for entry in entries]}))
    manifest_path.chmod(0o600)
    targets = load_connector_targets(manifest_path)
    runtime.connector_environments = ConnectorEnvironmentService(
        runtime.authorization,
        SqlConnectorEnvironmentStore.from_engine(ctx.engine),
        runtime.registry,
        targets,
    )
    runtime.assembly_drafts = AssemblyDraftService(
        runtime.authorization,
        SqlAssemblyDraftStore.from_engine(ctx.engine),
        runtime.registry,
        runtime.runtime_policies,
        server_deployment_catalog(),
        runtime.knowledge,
        runtime.connector_environments,
    )
    yield ctx


async def connector(ctx: Context) -> dict[str, Any]:
    parent = await ctx.create("connectors")
    binding = document_connector_binding()
    response = await ctx.client.post(
        f"/api/v1/connectors/{parent['id']}/versions",
        json={
            "expected_current_version": 0,
            "name": "Actual packaged connector",
            "binding_id": binding.binding_id,
            "schemas": {
                "input_schema_json": json.dumps(DocumentReadInput.model_json_schema()),
                "output_schema_json": json.dumps(DocumentReadOutput.model_json_schema()),
                "input_schema_checksum": binding.input_schema_checksum,
                "output_schema_checksum": binding.output_schema_checksum,
            },
            "governance": {"summary": "Read synthetic documents"},
            "reason": "actual handler pin",
        },
        headers={"If-Match": "1", "Idempotency-Key": uuid4().hex},
    )
    assert response.status_code == 201, response.text
    row = response.json()
    snapshot = row["snapshot"]
    definition = snapshot["definition"]
    return {
        "reference": {
            "kind": "connector",
            "scope": snapshot["scope"],
            "object_id": snapshot["object_id"],
            "version": 1,
            "checksum": row["checksum"],
            "schema_version": 1,
        },
        **{
            key: definition[key]
            for key in (
                "binding_id",
                "implementation_digest",
                "input_schema_checksum",
                "output_schema_checksum",
            )
        },
    }


async def facts(ctx: Context) -> str:
    values = {}
    async with ctx.engine.connect() as connection:
        for table in (
            "connector_environments",
            "connector_environment_bindings",
            "connectors",
            "connector_versions",
            "audit_events",
            "outbox_events",
            "employee_assembly_drafts",
            "employee_assembly_draft_revisions",
            "employee_releases",
            "tasks",
            "temporal_dispatch_records",
        ):
            rows = await connection.execute(
                text(
                    f'SELECT row_to_json(t)::text FROM "{table}" t '  # noqa: S608 -- fixed table names
                    "WHERE tenant_id=:tenant"
                ),
                {"tenant": ctx.ids["tenant"]},
            )
            values[table] = sorted(rows.scalars())
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


def creation(ctx: Context, dep: dict[str, Any], *, owner: UUID | None = None) -> dict[str, Any]:
    return {
        "metadata": {
            "business_key": "environment." + uuid4().hex,
            "name": "Synthetic document environment",
            "organization_id": str(ctx.scopes[0]),
            "owner_principal_id": str(owner or ctx.ids["owner"]),
            "reason": "freeze enrolled server target",
        },
        "connector": dep,
        "target_key": "tenant.v1",
    }


async def create(ctx: Context, body: dict[str, Any], key: str | None = None) -> dict[str, Any]:
    response = await ctx.client.post(
        "/api/v1/connector-environment-bindings",
        json=body,
        headers={"Idempotency-Key": key or uuid4().hex},
    )
    assert response.status_code == 201, response.text
    result: dict[str, Any] = response.json()
    assert response.headers["ETag"] == f'"{result["revision"]}"'
    return result


async def test_runtime_role_pins_connector_without_updating_its_immutable_version(
    environments: Context,
) -> None:
    ctx = environments
    dep = await connector(ctx)
    engine = create_async_engine(owned_runtime_url())
    try:
        async with engine.connect() as connection:
            assert await connection.scalar(text("SELECT current_user")) == "gridcrew"
            assert not await connection.scalar(
                text("SELECT has_table_privilege(current_user, 'connector_versions', 'UPDATE')")
            )
        runtime = ctx.app.state.runtime
        runtime.connector_environments = ConnectorEnvironmentService(
            runtime.authorization,
            SqlConnectorEnvironmentStore.from_engine(engine),
            runtime.registry,
            runtime.connector_environments._targets,
        )
        result = await create(ctx, creation(ctx, dep))
        assert result["reference"]["version"] == 1
    finally:
        await engine.dispose()


async def test_create_hides_protected_configuration_in_api_audit_and_outbox(
    environments: Context,
) -> None:
    ctx = environments
    dep = await connector(ctx)
    body = creation(ctx, dep)
    key = uuid4().hex
    row = await create(ctx, body, key)
    before = await facts(ctx)
    assert await create(ctx, body, key) == row and await facts(ctx) == before
    response = await ctx.client.get("/api/v1/connector-environment-bindings/" + row["id"])
    assert response.status_code == 200 and response.json() == row
    assert row["reference"]["version"] == 1 and row["credential_reference_configured"] is True
    for hidden in (
        "http://127.0.0.1:18080",
        "GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN",
        "endpoint_allowlist",
        'credential_ref"',
    ):
        assert hidden not in response.text
    async with ctx.engine.connect() as connection:
        for table in ("audit_events", "outbox_events"):
            rows = await connection.execute(
                text(
                    f'SELECT row_to_json(t)::text FROM "{table}" t '  # noqa: S608 -- fixed names
                    "WHERE tenant_id=:tenant"
                ),
                {"tenant": ctx.ids["tenant"]},
            )
            assert all(
                "127.0.0.1:18080" not in value and "SYNTHETIC_DOCUMENTS_TOKEN" not in value
                for value in rows.scalars()
            )
        snapshot = await connection.scalar(
            text(
                "SELECT snapshot FROM connector_environment_bindings "
                "WHERE tenant_id=:tenant AND object_id=:id AND version=1"
            ),
            {"tenant": ctx.ids["tenant"], "id": UUID(row["id"])},
        )
        assert snapshot["definition"]["target"]["endpoint_allowlist"] == ["http://127.0.0.1:18080"]


async def test_revisions_cas_original_receipt_and_historical_reference(
    environments: Context,
) -> None:
    ctx = environments
    dep = await connector(ctx)
    initial = await create(ctx, creation(ctx, dep))
    path = "/api/v1/connector-environment-bindings/" + initial["id"]
    body = {
        "expected_current_version": 1,
        "connector": dep,
        "target_key": "org.v1",
        "reason": "new frozen target",
    }
    headers = {"If-Match": "1", "Idempotency-Key": uuid4().hex}
    response = await ctx.client.post(path + "/revisions", json=body, headers=headers)
    assert response.status_code == 201, response.text
    current = response.json()
    assert current["revision"] == 2 and current["reference"]["version"] == 2
    before = await facts(ctx)
    replay = await ctx.client.post(path + "/revisions", json=body, headers=headers)
    assert replay.status_code == 201 and replay.json() == current and await facts(ctx) == before
    stale = await ctx.client.post(
        path + "/revisions", json=body, headers={**headers, "Idempotency-Key": uuid4().hex}
    )
    assert stale.status_code == 409 and await facts(ctx) == before
    record = await ctx.app.state.runtime.connector_environments.get_version(
        ctx.selected,
        AssetVersionContract.model_validate(initial["reference"]),
    )
    assert record.snapshot.version == 1 and record.checksum == initial["reference"]["checksum"]
    old = await ctx.client.get(path + "/versions/1")
    assert old.status_code == 200, old.text
    assert old.json()["reference"] == initial["reference"]
    assert old.json()["target_key"] == "tenant.v1"
    assert old.json()["current_version"] == 2
    assert "http://127.0.0.1" not in old.text
    assert "env:GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN" not in old.text
    exact_current = await ctx.client.get(path + "/versions/2")
    assert (
        exact_current.status_code == 200
        and exact_current.json()["reference"] == current["reference"]
    )
    assert (await ctx.client.get(path + "/versions/3")).status_code == 404
    assert await facts(ctx) == before
    async with ctx.engine.begin() as connection:
        with pytest.raises(DBAPIError, match="immutable"):
            async with connection.begin_nested():
                await connection.execute(
                    text(
                        "UPDATE connector_environment_bindings SET credential_ref=NULL "
                        "WHERE tenant_id=:tenant AND object_id=:id AND version=1"
                    ),
                    {"tenant": ctx.ids["tenant"], "id": UUID(initial["id"])},
                )


async def test_scope_owner_source_permissions_and_target_scope_reject_without_mutation(
    environments: Context,
) -> None:
    ctx = environments
    dep = await connector(ctx)
    row = await create(ctx, creation(ctx, dep))
    before = await facts(ctx)
    path = "/api/v1/connector-environment-bindings/" + row["id"]
    for who, status in (("workspace", 403), ("env_owned_reader", 403), ("other", 404)):
        ctx.selected = ctx.actors[who]
        assert (await ctx.client.get(path)).status_code == status and await facts(ctx) == before
        assert (await ctx.client.get(path + "/versions/1")).status_code == status
        assert await facts(ctx) == before
    ctx.selected = ctx.actors["env_reader"]
    assert (await ctx.client.get(path)).status_code == 200
    response = await ctx.client.post(
        path + "/revisions",
        json={
            "expected_current_version": 1,
            "connector": dep,
            "target_key": "org.v1",
            "reason": "deny",
        },
        headers={"If-Match": "1", "Idempotency-Key": uuid4().hex},
    )
    assert response.status_code == 403 and await facts(ctx) == before
    ctx.selected = ctx.actors["env_manager_no_read"]
    response = await ctx.client.post(
        "/api/v1/connector-environment-bindings",
        json=creation(ctx, dep),
        headers={"Idempotency-Key": uuid4().hex},
    )
    assert response.status_code == 403 and await facts(ctx) == before
    ctx.selected = ctx.actors["knowledge_admin"]
    for target in ("missing.v1", "workspace.v1"):
        response = await ctx.client.post(
            "/api/v1/connector-environment-bindings",
            json={**creation(ctx, dep), "target_key": target},
            headers={"Idempotency-Key": uuid4().hex},
        )
        assert response.status_code == 503 and await facts(ctx) == before
    owned = await create(ctx, creation(ctx, dep, owner=ctx.actors["env_owned_reader"].principal_id))
    ctx.selected = ctx.actors["env_owned_reader"]
    assert (
        await ctx.client.get("/api/v1/connector-environment-bindings/" + owned["id"])
    ).status_code == 403
    assert (await ctx.client.get("/api/v1/connector-environment-bindings")).json()["total"] == 0


async def test_concurrent_revisions_have_one_winner(environments: Context) -> None:
    ctx = environments
    dep = await connector(ctx)
    row = await create(ctx, creation(ctx, dep))
    path = "/api/v1/connector-environment-bindings/" + row["id"] + "/revisions"

    async def revise(target: str) -> int:
        response = await ctx.client.post(
            path,
            json={
                "expected_current_version": 1,
                "connector": dep,
                "target_key": target,
                "reason": "concurrent freeze",
            },
            headers={"If-Match": "1", "Idempotency-Key": uuid4().hex},
        )
        return response.status_code

    assert sorted(await asyncio.gather(revise("org.v1"), revise("tenant.v1"))) == [201, 409]


async def test_draft_selection_and_target_retirement_require_current_admission(
    environments: Context,
) -> None:
    from gridcrew_application.connector_environments import ConnectorEnvironmentNotReady
    from gridcrew_contracts.assembly import AssetVersionContract

    ctx = environments
    dep = await connector(ctx)
    row = await create(ctx, creation(ctx, dep))
    draft = await create_draft(ctx)
    path = f"/api/v1/employee-assembly-drafts/{draft['snapshot']['draft_id']}"
    response = await ctx.client.patch(
        path,
        json={
            "content": {**draft["snapshot"]["content"], "environments": [row["reference"]]},
            "reason": "pin actual environment",
        },
        headers={"If-Match": "1", "Idempotency-Key": uuid4().hex},
    )
    assert response.status_code == 200, response.text
    runtime = ctx.app.state.runtime
    runtime.connector_environments._targets = ConnectorTargetCatalog(())
    before = await facts(ctx)
    assert (
        await ctx.client.get("/api/v1/connector-environment-bindings/" + row["id"])
    ).status_code == 200
    with pytest.raises(ConnectorEnvironmentNotReady):
        await runtime.connector_environments.get_version(
            ctx.selected, AssetVersionContract.model_validate(row["reference"]), writing=True
        )
    response = await ctx.client.patch(
        path,
        json={"content": response.json()["snapshot"]["content"], "reason": "retired target"},
        headers={"If-Match": "2", "Idempotency-Key": uuid4().hex},
    )
    assert response.status_code == 503 and await facts(ctx) == before


async def test_authentication_and_origin_guards_cover_five_methods(environments: Context) -> None:
    from gridcrew_api.app import _platform_subject

    ctx = environments
    dep = await connector(ctx)
    row = await create(ctx, creation(ctx, dep))
    before = await facts(ctx)
    ctx.app.dependency_overrides.pop(_platform_subject)
    base = "/api/v1/connector-environment-bindings"
    methods = (
        ("GET", base),
        ("GET", base + "/targets"),
        ("POST", base),
        ("GET", base + "/" + row["id"]),
        ("GET", base + "/" + row["id"] + "/versions/1"),
        ("POST", base + "/" + row["id"] + "/revisions"),
    )
    for method, path in methods:
        response = await ctx.client.request(
            method, path, json={}, headers={"If-Match": "1", "Idempotency-Key": uuid4().hex}
        )
        assert response.status_code == 401 and await facts(ctx) == before
    ctx.client.cookies.set("gridcrew_session", "untrusted")
    try:
        for method, path in methods:
            if method == "GET":
                continue
            response = await ctx.client.post(
                path,
                json={},
                headers={
                    "If-Match": "1",
                    "Idempotency-Key": uuid4().hex,
                    "Origin": "https://outside.invalid",
                },
            )
            assert response.status_code == 403 and await facts(ctx) == before
    finally:
        ctx.client.cookies.clear()


async def test_target_discovery_scope_revocation_and_safe_projection(environments: Context) -> None:
    """Prepared native case; not run while Docker/database verification is deferred."""
    ctx = environments
    ctx.selected = ctx.actors["env_manager_no_read"]
    url = "/api/v1/connector-environment-bindings/targets"
    before = await facts(ctx)
    for params, count in (
        ({}, 1),
        ({"organization_id": str(ctx.scopes[0])}, 2),
        ({"organization_id": str(ctx.scopes[0]), "workspace_id": str(ctx.scopes[2])}, 3),
    ):
        response = await ctx.client.get(url, params=params)
        assert response.status_code == 200 and response.json()["total"] == count
        assert response.headers["cache-control"] == "no-store"
        assert "127.0.0.1" not in response.text and "endpoint_allowlist" not in response.text
        assert "env:GRIDCREW" not in response.text and await facts(ctx) == before
    ctx.selected = ctx.actors["env_reader"]
    response = await ctx.client.get(url)
    assert response.status_code == 403 and "target_key" not in response.text
    ctx.selected = ctx.actors["env_manager_no_read"]
    async with ctx.engine.begin() as connection:
        await connection.execute(
            text("UPDATE role_assignments SET status='disabled', version=version+1 WHERE id=:id"),
            {"id": ctx.assignments["env_manager_no_read"]},
        )
    response = await ctx.client.get(url)
    assert response.status_code == 403 and "target_key" not in response.text
    assert await facts(ctx) == before


async def test_bad_pins_and_cursor_reuse_are_rejected(environments: Context) -> None:
    ctx = environments
    dep = await connector(ctx)
    await create(ctx, creation(ctx, dep))
    await create(ctx, creation(ctx, dep))
    base = "/api/v1/connector-environment-bindings"
    response = await ctx.client.get(base, params={"limit": 1})
    assert response.status_code == 200 and response.json()["total"] == 2
    cursor = response.json()["next_cursor"]
    before = await facts(ctx)
    ctx.selected = ctx.actors["env_reader"]
    assert (await ctx.client.get(base, params={"cursor": cursor})).status_code == 422
    ctx.selected = ctx.actors["knowledge_admin"]
    for case, status in (("sha", 422), ("missing", 404), ("tenant", 422), ("schema", 422)):
        damaged = json.loads(json.dumps(dep))
        if case == "sha":
            damaged["reference"]["checksum"] = "0" * 64
        elif case == "missing":
            damaged["reference"]["object_id"] = str(uuid4())
        elif case == "schema":
            damaged["reference"]["schema_version"] = 99
        else:
            damaged["reference"]["scope"]["tenant_id"] = str(uuid4())
        response = await ctx.client.post(
            base, json=creation(ctx, damaged), headers={"Idempotency-Key": uuid4().hex}
        )
        assert response.status_code == status, response.text
        assert await facts(ctx) == before


async def test_typed_snapshot_columns_cannot_diverge(environments: Context) -> None:
    ctx = environments
    dep = await connector(ctx)
    row = await create(ctx, creation(ctx, dep))
    before = await facts(ctx)
    async with ctx.engine.begin() as connection:
        original = (
            (
                await connection.execute(
                    text(
                        "SELECT * FROM connector_environment_bindings "
                        "WHERE tenant_id=:tenant AND object_id=:id AND version=1"
                    ),
                    {"tenant": ctx.ids["tenant"], "id": UUID(row["id"])},
                )
            )
            .mappings()
            .one()
        )
        for case in ("allowlist", "credential", "checksum"):
            with pytest.raises(DBAPIError, match="environment"):
                async with connection.begin_nested():
                    identity = uuid4()
                    body = json.loads(json.dumps(original["snapshot"]))
                    body["object_id"] = str(identity)
                    await connection.execute(
                        text(
                            "INSERT INTO connector_environments "
                            "(id,tenant_id,organization_id,owner_principal_id,business_key,name,"
                            "created_by,updated_by) "
                            "VALUES (:id,:tenant,:org,:actor,:key,'Mismatch test',:actor,:actor)"
                        ),
                        {
                            "id": identity,
                            "tenant": ctx.ids["tenant"],
                            "org": ctx.scopes[0],
                            "actor": ctx.ids["owner"],
                            "key": "mismatch." + identity.hex,
                        },
                    )
                    await connection.execute(
                        text(
                            "INSERT INTO connector_environment_bindings "
                            "(tenant_id,object_id,version,snapshot,checksum,created_by,connector_id,connector_version,"
                            "endpoint_allowlist,endpoint_allowlist_checksum,credential_ref) VALUES "
                            "(:tenant,:id,1,CAST(:body AS jsonb),:sha,:actor,:connector,1,"
                            "CAST(:allowlist AS jsonb),"
                            ":allowlist_sha,:credential)"
                        ),
                        {
                            "tenant": ctx.ids["tenant"],
                            "id": identity,
                            "body": json.dumps(body),
                            "sha": "0" * 64
                            if case == "checksum"
                            else hashlib.sha256(assembly_bytes(body)).hexdigest(),
                            "actor": ctx.ids["owner"],
                            "connector": UUID(dep["reference"]["object_id"]),
                            "allowlist": json.dumps(
                                ["http://127.0.0.1:18081"]
                                if case == "allowlist"
                                else original["endpoint_allowlist"]
                            ),
                            "allowlist_sha": original["endpoint_allowlist_checksum"],
                            "credential": "env:UNRELATED"
                            if case == "credential"
                            else original["credential_ref"],
                        },
                    )
                    await connection.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    assert await facts(ctx) == before


async def test_environment_history_cannot_lose_snapshot_protection(environments: Context) -> None:
    ctx = environments
    await create(ctx, creation(ctx, await connector(ctx)))
    before = await facts(ctx)
    with pytest.raises(Exception, match="cannot discard typed environment snapshot protection"):
        async with ctx.engine.begin() as connection:
            await connection.run_sync(
                lambda sync: run_downgrade_guard(sync, "0021_m3_environment_snapshot")
            )
    async with ctx.engine.connect() as connection:
        assert await connection.scalar(text("SELECT version_num FROM alembic_version")) == M3_HEAD
    assert await facts(ctx) == before
