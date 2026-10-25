"""Actual SQL environment authoring; subjects are fixtures, target health is unverified."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import AsyncIterator
from importlib import import_module
from pathlib import Path
from types import ModuleType
from typing import Any
from uuid import UUID, uuid4

import pytest
from asyncpg.exceptions import CheckViolationError  # type: ignore[import-untyped]
from gridcrew_api.connector_target_configuration import load_connector_targets
from gridcrew_api.registry_catalog import server_deployment_catalog
from gridcrew_application.connector_environments import ConnectorEnvironmentService
from gridcrew_application.connector_targets import ConnectorTarget, ConnectorTargetCatalog
from gridcrew_application.document_publications import PublicationTarget
from gridcrew_application.employee_assembly import AssemblyDraftService
from gridcrew_application.policy import Action
from gridcrew_application.registry import RegistryService
from gridcrew_contracts.assembly import AssetVersionContract
from gridcrew_contracts.document_connector import DocumentReadInput, DocumentReadOutput
from gridcrew_contracts.document_publications import (
    PUBLICATION_CONNECTOR_BINDING,
    PUBLICATION_PROFILE,
    publication_protocol_schemas,
)
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_domain.assembly import AssetScope
from gridcrew_persistence.connector_environments import SqlConnectorEnvironmentStore
from gridcrew_persistence.employee_assembly import SqlAssemblyDraftStore
from gridcrew_persistence.registry import SqlRegistryStore
from gridcrew_tool_gateway.document_connector import document_connector_binding
from gridcrew_tool_gateway.publication_bindings import publication_bindings
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, async_sessionmaker, create_async_engine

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


# The publication cases below use the actual Registry/Environment services and
# production SQL stores. Only their session ownership changes: API commits release
# savepoints inside one caller-owned transaction, which is rolled back after the
# case. No trigger is disabled and no business table is replaced or shadowed.
@pytest.fixture
async def publication_environments(
    environments: Context, tmp_path: Path
) -> AsyncIterator[tuple[Context, AsyncConnection]]:
    ctx = environments
    runtime = ctx.app.state.runtime
    original_registry = runtime.registry
    original_environments = runtime.connector_environments
    async with ctx.engine.connect() as connection:
        transaction = await connection.begin()
        sessions = async_sessionmaker(
            connection, expire_on_commit=False, join_transaction_mode="create_savepoint"
        )
        runtime.registry = RegistryService(
            runtime.authorization, SqlRegistryStore(sessions), server_deployment_catalog()
        )
        runtime.connector_environments = ConnectorEnvironmentService(
            runtime.authorization,
            SqlConnectorEnvironmentStore(sessions),
            runtime.registry,
            original_environments._targets,
        )
        _publication_targets(ctx, tmp_path)
        try:
            yield ctx, connection
        finally:
            runtime.registry = original_registry
            runtime.connector_environments = original_environments
            if transaction.is_active:
                await transaction.rollback()


def _publication_targets(ctx: Context, directory: Path, *, timeout: int = 10) -> None:
    scope = AssetScope(ctx.ids["tenant"], ctx.scopes[0])
    origin = "http://127.0.0.1:18443"
    entries = (
        PublicationTarget(
            "publication.v1",
            scope,
            origin,
            "env:GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN",
            timeout,
        ),
        # Same physical source, with the independently enrolled old read pair.
        # Optional credentials and the original 60-second read limit stay valid.
        ConnectorTarget("publication-reader.v1", scope, origin, None, 60),
    )
    path = directory / "publication-targets.json"
    path.write_text(json.dumps({"targets": [value.payload() for value in entries]}))
    path.chmod(0o600)
    ctx.app.state.runtime.connector_environments._targets = load_connector_targets(path)


async def _publication_connector(ctx: Context) -> dict[str, Any]:
    parent = await ctx.create("connectors")
    binding = publication_bindings()[1]
    input_schema, output_schema = publication_protocol_schemas()
    response = await ctx.client.post(
        f"/api/v1/connectors/{parent['id']}/versions",
        json={
            "expected_current_version": 0,
            "name": "Actual packaged publication connector",
            "binding_id": binding.binding_id,
            "schemas": {
                "input_schema_json": json.dumps(input_schema),
                "output_schema_json": json.dumps(output_schema),
                "input_schema_checksum": binding.input_schema_checksum,
                "output_schema_checksum": binding.output_schema_checksum,
            },
            "governance": {"summary": "Isolated synthetic document publication"},
            "reason": "actual protected publication handler pin",
        },
        headers={"If-Match": "1", "Idempotency-Key": uuid4().hex},
    )
    assert response.status_code == 201, response.text
    row = response.json()
    snapshot, definition = row["snapshot"], row["snapshot"]["definition"]
    assert row["checksum"] == hashlib.sha256(assembly_bytes(snapshot)).hexdigest()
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
            name: definition[name]
            for name in (
                "binding_id",
                "implementation_digest",
                "input_schema_checksum",
                "output_schema_checksum",
            )
        },
    }


async def _publication_facts(ctx: Context, connection: AsyncConnection) -> str:
    """Same business set as facts(), including this outer transaction's real rows."""
    values = {}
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
                f'SELECT row_to_json(t)::text FROM "{table}" t '  # noqa: S608 -- fixed tables
                "WHERE tenant_id=:tenant"
            ),
            {"tenant": ctx.ids["tenant"]},
        )
        values[table] = sorted(rows.scalars())
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


async def _environment_row(
    ctx: Context, connection: AsyncConnection, identity: str
) -> dict[str, Any]:
    rows = await connection.execute(
        text(
            "SELECT * FROM connector_environment_bindings "
            "WHERE tenant_id=:tenant AND object_id=:identity AND version=1"
        ),
        {"tenant": ctx.ids["tenant"], "identity": UUID(identity)},
    )
    return dict(rows.mappings().one())


async def _check_environment_constraints(connection: AsyncConnection) -> None:
    await connection.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    await connection.execute(text("SET CONSTRAINTS ALL DEFERRED"))


@pytest.mark.parametrize("request_seconds", [1, 30])
async def test_publication_environment_actual_api_and_same_source_read_alias(
    publication_environments: tuple[Context, AsyncConnection], tmp_path: Path, request_seconds: int
) -> None:
    """Real API/SQL/typed target; no HTTP write, Tool approval or model is performed."""
    ctx, connection = publication_environments
    _publication_targets(ctx, tmp_path, timeout=request_seconds)
    dependency = await _publication_connector(ctx)
    body = {**creation(ctx, dependency), "target_key": "publication.v1"}
    key = uuid4().hex
    published = await create(ctx, body, key)
    await _check_environment_constraints(connection)
    assert published["protocol_profile"] == PUBLICATION_PROFILE
    assert published["connector"]["binding_id"] == PUBLICATION_CONNECTOR_BINDING
    assert published["credential_reference_configured"] is True
    before = await _publication_facts(ctx, connection)
    assert await create(ctx, body, key) == published
    await _check_environment_constraints(connection)
    assert await _publication_facts(ctx, connection) == before
    path = "/api/v1/connector-environment-bindings/" + published["id"]
    for suffix in ("", "/versions/1"):
        response = await ctx.client.get(path + suffix)
        assert response.status_code == 200, response.text
        assert response.json()["reference"] == published["reference"]
        assert "127.0.0.1" not in response.text
        assert "GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN" not in response.text
    stored = await _environment_row(ctx, connection, published["id"])
    snapshot = stored["snapshot"]
    target = snapshot["definition"]["target"]
    assert target["request_timeout_seconds"] == request_seconds
    assert snapshot["definition"]["connector"] == dependency
    assert stored["checksum"] == hashlib.sha256(assembly_bytes(snapshot)).hexdigest()
    assert stored["checksum"] == published["reference"]["checksum"]
    assert (
        snapshot["definition"]["target_checksum"]
        == hashlib.sha256(assembly_bytes(target)).hexdigest()
    )
    assert (
        stored["endpoint_allowlist_checksum"]
        == hashlib.sha256(assembly_bytes(target["endpoint_allowlist"])).hexdigest()
    )
    old_dependency = await connector(ctx)
    reader = await create(
        ctx, {**creation(ctx, old_dependency), "target_key": "publication-reader.v1"}
    )
    await _check_environment_constraints(connection)
    read_row = await _environment_row(ctx, connection, reader["id"])
    read_target = read_row["snapshot"]["definition"]["target"]
    assert reader["protocol_profile"] == "gridcrew.synthetic.documents.http.v1"
    assert reader["credential_reference_configured"] is False
    assert read_target["endpoint_allowlist"] == target["endpoint_allowlist"]
    assert read_target["request_timeout_seconds"] == 60
    assert read_target["credential_ref"] is None
    assert read_row["checksum"] == hashlib.sha256(assembly_bytes(read_row["snapshot"])).hexdigest()


def _constraint_probe_checksum(value: object) -> str:
    """Reseal invalid SQL probes without Python's earlier integer-only rejection.

    Encoding matches assembly_bytes for legal snapshots. A float remains invalid
    in both production canonical JSON and the publication timeout predicate; the
    real installed database constraints, rather than this helper, must reject it.
    """
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


async def _insert_environment_snapshot(
    ctx: Context, connection: AsyncConnection, snapshot: dict[str, Any]
) -> UUID:
    """Insert a complete legal parent/version graph; constraints remain installed."""
    identity = uuid4()
    snapshot["object_id"], snapshot["version"] = str(identity), 1
    definition, scope = snapshot["definition"], snapshot["scope"]
    target = definition["target"]
    allowlist = target["endpoint_allowlist"]
    definition["target_checksum"] = _constraint_probe_checksum(target)
    definition["endpoint_allowlist_checksum"] = _constraint_probe_checksum(allowlist)
    values = {
        "identity": identity,
        "tenant": ctx.ids["tenant"],
        "organization": UUID(scope["organization_id"]) if scope["organization_id"] else None,
        "workspace": UUID(scope["workspace_id"]) if scope["workspace_id"] else None,
        "actor": ctx.ids["owner"],
        "key": "publication.constraint." + identity.hex,
        "name": definition["name"],
        "body": json.dumps(snapshot),
        "checksum": _constraint_probe_checksum(snapshot),
        "connector": UUID(definition["connector"]["reference"]["object_id"]),
        "connector_version": definition["connector"]["reference"]["version"],
        "allowlist": json.dumps(allowlist),
        "allowlist_checksum": definition["endpoint_allowlist_checksum"],
        "credential": target.get("credential_ref"),
    }
    await connection.execute(
        text(
            "INSERT INTO connector_environments (id,tenant_id,organization_id,workspace_id,"
            "owner_principal_id,business_key,name,created_by,updated_by) VALUES "
            "(:identity,:tenant,:organization,:workspace,:actor,:key,:name,:actor,:actor)"
        ),
        values,
    )
    await connection.execute(
        text(
            "INSERT INTO connector_environment_bindings (tenant_id,object_id,version,snapshot,"
            "checksum,created_by,connector_id,connector_version,endpoint_allowlist,"
            "endpoint_allowlist_checksum,credential_ref) VALUES "
            "(:tenant,:identity,1,CAST(:body AS jsonb),:checksum,:actor,:connector,"
            ":connector_version,CAST(:allowlist AS jsonb),:allowlist_checksum,:credential)"
        ),
        values,
    )
    await connection.execute(
        text(
            "UPDATE connector_environments SET current_version=1 "
            "WHERE tenant_id=:tenant AND id=:identity"
        ),
        values,
    )
    return identity


def _damage_publication_target(snapshot: dict[str, Any], case: str) -> None:
    target = snapshot["definition"]["target"]
    if case == "read_binding_publication_profile":
        target.update(
            protocol_profile=PUBLICATION_PROFILE,
            credential_ref="env:GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN",
            request_timeout_seconds=10,
        )
    elif case == "publication_binding_read_profile":
        target["protocol_profile"] = "gridcrew.synthetic.documents.http.v1"
    elif case.startswith("unknown_"):
        target[case.removeprefix("unknown_")] = "gridcrew.unknown.v1"
    elif case.startswith("null_"):
        target[case.removeprefix("null_")] = None
    elif case.startswith("missing_"):
        target.pop(case.removeprefix("missing_"))
    elif case == "publication_without_organization":
        target["scope"]["organization_id"] = None
    elif case == "wrong_credential":
        target["credential_ref"] = "env:UNRELATED"
    else:
        timeouts: dict[str, object] = {
            "timeout_zero": 0,
            "timeout_31": 31,
            "timeout_float": 1.5,
            "timeout_bool": True,
            "timeout_string": "10",
        }
        target["request_timeout_seconds"] = timeouts[case]


@pytest.mark.parametrize(
    "cases",
    [
        pytest.param(
            ("read_binding_publication_profile", "publication_binding_read_profile"),
            id="crossed-protocol-binding-pairs",
        ),
        pytest.param(
            (
                "unknown_protocol_profile",
                "unknown_binding_id",
                "null_protocol_profile",
                "null_binding_id",
                "missing_protocol_profile",
                "missing_binding_id",
            ),
            id="unknown-null-missing-pairs",
        ),
        pytest.param(("publication_without_organization",), id="publication-organization"),
        pytest.param(
            ("null_credential_ref", "missing_credential_ref", "wrong_credential"),
            id="publication-credentials",
        ),
        pytest.param(
            (
                "timeout_zero",
                "timeout_31",
                "timeout_float",
                "timeout_bool",
                "timeout_string",
                "null_request_timeout_seconds",
                "missing_request_timeout_seconds",
            ),
            id="strict-publication-timeout",
        ),
    ],
)
async def test_publication_graph_rejects_rehashed_invalid_inserts_and_immutable_updates(
    publication_environments: tuple[Context, AsyncConnection], cases: tuple[str, ...]
) -> None:
    ctx, connection = publication_environments
    pub = await create(
        ctx, {**creation(ctx, await _publication_connector(ctx)), "target_key": "publication.v1"}
    )
    read = await create(
        ctx, {**creation(ctx, await connector(ctx)), "target_key": "publication-reader.v1"}
    )
    await _check_environment_constraints(connection)
    pub_row = await _environment_row(ctx, connection, pub["id"])
    read_row = await _environment_row(ctx, connection, read["id"])
    # A positive real INSERT using the same helper proves that negative cases
    # are not failing because of an incomplete parent/dependency graph.
    async with connection.begin_nested():
        await _insert_environment_snapshot(
            ctx, connection, json.loads(json.dumps(pub_row["snapshot"]))
        )
        await _check_environment_constraints(connection)
    before = await _publication_facts(ctx, connection)
    for case in cases:
        # Match the dependency to the target binding in both crossed-pair cases;
        # otherwise an unrelated binding/dependency mismatch could mask the pair.
        source = read_row if case == "read_binding_publication_profile" else pub_row
        damaged = json.loads(json.dumps(source["snapshot"]))
        _damage_publication_target(damaged, case)
        with pytest.raises(DBAPIError) as rejected:
            async with connection.begin_nested():
                await _insert_environment_snapshot(ctx, connection, damaged)
                await _check_environment_constraints(connection)
        assert getattr(rejected.value.orig, "sqlstate", None) == "23514", case
        message = str(rejected.value.orig)
        if case == "timeout_float":
            # Both are installed SQL guards; do not claim predicate coverage if
            # the shared canonical JSON guard rejects the float first.
            assert (
                "typed environment" in message
                or "M3 canonical JSON requires integer numbers" in message
            ), case
        else:
            assert "typed environment" in message, case
        assert await _publication_facts(ctx, connection) == before
        # Independently exercise the existing immutable-version UPDATE guard.
        # This is explicitly not counted as proof of the INSERT predicate.
        damaged["object_id"] = str(source["object_id"])
        definition, target = damaged["definition"], damaged["definition"]["target"]
        definition["target_checksum"] = _constraint_probe_checksum(target)
        definition["endpoint_allowlist_checksum"] = _constraint_probe_checksum(
            target["endpoint_allowlist"]
        )
        with pytest.raises(DBAPIError, match="immutable"):
            async with connection.begin_nested():
                await connection.execute(
                    text(
                        "UPDATE connector_environment_bindings SET snapshot=CAST(:body AS jsonb),"
                        "checksum=:checksum,credential_ref=:credential "
                        "WHERE tenant_id=:tenant AND object_id=:identity AND version=1"
                    ),
                    {
                        "body": json.dumps(damaged),
                        "checksum": _constraint_probe_checksum(damaged),
                        "credential": target.get("credential_ref"),
                        "tenant": ctx.ids["tenant"],
                        "identity": source["object_id"],
                    },
                )
                await _check_environment_constraints(connection)
        assert await _publication_facts(ctx, connection) == before


def _publication_environment_migration() -> ModuleType:
    return import_module("migrations.versions.0068_m3_publication_environment")


def _downgrade_publication_environment(connection: Any) -> None:
    """Actual target revision; the old shared helper only permits0020/0021."""
    from alembic.config import Config
    from alembic.operations import Operations
    from alembic.runtime.environment import EnvironmentContext
    from alembic.script import ScriptDirectory

    from tests.integration.test_m3_registry_migrations import ROOT

    config = Config(ROOT / "migrations/alembic.ini")
    script = ScriptDirectory.from_config(config)
    with EnvironmentContext(config, script) as environment:
        environment.configure(connection=connection)
        with Operations.context(environment.get_context()):
            script.get_revision("0068_m3_publication_environment").module.downgrade()


async def _environment_function_catalog(connection: AsyncConnection) -> list[tuple[Any, ...]]:
    return [
        tuple(row)
        for row in await connection.execute(
            text(
                "SELECT oid::bigint,proname,proowner::bigint,prolang::bigint,prosecdef,"
                "proleakproof,proisstrict,provolatile,proparallel,proconfig,proacl::text,prosrc "
                "FROM pg_proc WHERE oid IN "
                "('public.gridcrew_check_environment_snapshot(uuid,uuid,integer,boolean)'"
                "::regprocedure,'public.gridcrew_require_environment_snapshot()'::regprocedure) "
                "ORDER BY proname"
            )
        )
    ]


@pytest.mark.parametrize("history", ["actual_read_environment", "standalone_publication_connector"])
async def test_0068_actual_nonpublication_history_allows_exact_function_roundtrip(
    publication_environments: tuple[Context, AsyncConnection], history: str
) -> None:
    """Read history is not an empty DB; the complete migration test covers empty DBs."""
    ctx, connection = publication_environments
    if history == "actual_read_environment":
        await create(
            ctx, {**creation(ctx, await connector(ctx)), "target_key": "publication-reader.v1"}
        )
    else:
        await _publication_connector(ctx)
    await _check_environment_constraints(connection)
    migration = _publication_environment_migration()
    guard_query = migration.DOWNGRADE_GUARD.split("IF EXISTS (", 1)[1].split(") THEN", 1)[0]
    assert not await connection.scalar(text("SELECT EXISTS (" + guard_query + ")"))
    catalog = await _environment_function_catalog(connection)
    assert len(catalog) == 2
    checker = next(row for row in catalog if row[1] == migration.FUNCTION)
    assert checker[-1] == migration.updated_body()
    triggers = text(
        "SELECT oid,tgname,tgfoid,tgtype,tgenabled,tgdeferrable,tginitdeferred,"
        "pg_get_triggerdef(oid) FROM pg_trigger "
        "WHERE tgrelid='public.connector_environment_bindings'::regclass "
        "AND NOT tgisinternal ORDER BY oid"
    )
    original_triggers = (await connection.execute(triggers)).all()
    assert any(row[1] == "trg_environment_bindings_snapshot" for row in original_triggers)
    before = await _publication_facts(ctx, connection)
    await connection.run_sync(_downgrade_publication_environment)
    reverted = await _environment_function_catalog(connection)
    for old, current in zip(catalog, reverted, strict=True):
        assert old[:-1] == current[:-1]
        assert current[-1] == (
            migration.original_body() if old[1] == migration.FUNCTION else old[-1]
        )
    assert (await connection.execute(triggers)).all() == original_triggers
    await connection.exec_driver_sql(
        migration.replacement_sql(migration.original_body(), migration.updated_body())
    )
    assert await _environment_function_catalog(connection) == catalog
    assert (await connection.execute(triggers)).all() == original_triggers
    with pytest.raises(DBAPIError, match="Unexpected original"):
        async with connection.begin_nested():
            await connection.exec_driver_sql(
                migration.replacement_sql(migration.original_body(), migration.updated_body())
            )
    assert await _environment_function_catalog(connection) == catalog
    assert await _publication_facts(ctx, connection) == before
    assert await connection.scalar(text("SELECT version_num FROM alembic_version")) == M3_HEAD


async def test_0068_actual_publication_environment_history_prevents_downgrade(
    publication_environments: tuple[Context, AsyncConnection],
) -> None:
    ctx, connection = publication_environments
    published = await create(
        ctx, {**creation(ctx, await _publication_connector(ctx)), "target_key": "publication.v1"}
    )
    await _check_environment_constraints(connection)
    before = await _publication_facts(ctx, connection)
    original = await _environment_row(ctx, connection, published["id"])
    catalog = await _environment_function_catalog(connection)
    with pytest.raises(
        CheckViolationError, match="publication environment snapshot history"
    ) as rejected:
        async with connection.begin_nested():
            await connection.run_sync(_downgrade_publication_environment)
    assert rejected.value.sqlstate == "23514"
    assert await _environment_row(ctx, connection, published["id"]) == original
    assert await _publication_facts(ctx, connection) == before
    assert await _environment_function_catalog(connection) == catalog
    assert await connection.scalar(text("SELECT version_num FROM alembic_version")) == M3_HEAD
