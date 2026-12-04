"""Real SQL source/reference/authorization checks; fixture facts are not S4 retrieval proof."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from gridcrew_api.registry_catalog import server_deployment_catalog
from gridcrew_application.employee_assembly import AssemblyDraftService
from gridcrew_application.knowledge import KnowledgeService
from gridcrew_application.policy import Action
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_persistence.employee_assembly import SqlAssemblyDraftStore
from gridcrew_persistence.knowledge import SqlKnowledgeStore
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

from tests.integration.test_m3_assembly_draft_api import create as create_draft
from tests.integration.test_m3_assembly_draft_api import drafts as drafts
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
async def knowledge(drafts: Context) -> AsyncIterator[Context]:
    ctx = drafts
    read = Action.KNOWLEDGE_SNAPSHOT_READ.value
    manage = Action.KNOWLEDGE_SNAPSHOT_MANAGE.value
    sources = (Action.ARTIFACT_READ.value, Action.EVIDENCE_READ.value)
    async with ctx.engine.begin() as connection:
        ctx.actors["knowledge_admin"], ctx.assignments["knowledge_admin"] = await actor(
            connection, ctx.ids, (read, manage, *sources), principal=ctx.ids["owner"]
        )
        ctx.actors["knowledge_no_sources"], ctx.assignments["knowledge_no_sources"] = await actor(
            connection, ctx.ids, (read, manage)
        )
        ctx.actors["knowledge_reader"], ctx.assignments["knowledge_reader"] = await actor(
            connection, ctx.ids, (read,)
        )
        _, source_assignment = await actor(connection, ctx.ids, sources)
        await connection.execute(
            text("UPDATE role_assignments SET principal_id = :p WHERE id = :id"),
            {"p": ctx.actors["knowledge_reader"].principal_id, "id": source_assignment},
        )
        ctx.assignments["knowledge_reader_sources"] = source_assignment
        ctx.actors["knowledge_outside"], ctx.assignments["knowledge_outside"] = await actor(
            connection, ctx.ids, (read, manage, *sources), scope="organization", org=ctx.scopes[1]
        )
        ctx.actors["knowledge_owner"], ctx.assignments["knowledge_owner"] = await actor(
            connection, ctx.ids, (read, manage, *sources), conditions={"resource_owner": "actor"}
        )
        ctx.ids["knowledge_evidence"] = uuid4()
        ctx.actors["knowledge_org_reader"], ctx.assignments["knowledge_org_reader"] = await actor(
            connection, ctx.ids, (read,), scope="organization", org=ctx.scopes[0]
        )
        _, org_sources = await actor(connection, ctx.ids, sources)
        await connection.execute(
            text("UPDATE role_assignments SET principal_id = :p WHERE id = :id"),
            {"p": ctx.actors["knowledge_org_reader"].principal_id, "id": org_sources},
        )
        await connection.execute(
            text(
                "INSERT INTO evidence (id, tenant_id, source_kind, source, checksum, "
                "verification_status, verification_details, schema_version, actor_id, "
                "correlation_id, trace_id) VALUES (:id, :tenant, 'native_test_receipt', "
                "'urn:gridcrew:synthetic:native-knowledge-test', :sha, 'verified', "
                "CAST(:details AS jsonb), 1, :actor, 'native-knowledge', :trace)"
            ),
            {
                "id": ctx.ids["knowledge_evidence"],
                "tenant": ctx.ids["tenant"],
                "actor": ctx.ids["owner"],
                "sha": hashlib.sha256(b"synthetic native knowledge receipt").hexdigest(),
                "trace": "a" * 32,
                "details": json.dumps({"fixture_only": True}),
            },
        )
    ctx.selected = ctx.actors["knowledge_admin"]
    runtime = ctx.app.state.runtime
    runtime.knowledge = KnowledgeService(
        runtime.authorization, SqlKnowledgeStore.from_engine(ctx.engine)
    )
    runtime.assembly_drafts = AssemblyDraftService(
        runtime.authorization,
        SqlAssemblyDraftStore.from_engine(ctx.engine),
        runtime.registry,
        runtime.runtime_policies,
        server_deployment_catalog(),
        runtime.knowledge,
    )
    yield ctx


async def facts(ctx: Context) -> str:
    values = {}
    for table in (
        "knowledge_snapshots",
        "knowledge_snapshot_versions",
        "knowledge_snapshot_items",
        "employee_assembly_drafts",
        "employee_assembly_draft_revisions",
        "employee_releases",
        "audit_events",
        "outbox_events",
        "tasks",
        "temporal_dispatch_records",
    ):
        async with ctx.engine.connect() as connection:
            rows = await connection.execute(
                text(
                    f'SELECT row_to_json(t)::text FROM "{table}" t '  # noqa: S608 -- fixed tables
                    "WHERE tenant_id = :tenant"
                ),
                {"tenant": ctx.ids["tenant"]},
            )
            values[table] = sorted(rows.scalars())
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


async def payload(ctx: Context, *, workspace: bool = True) -> dict[str, Any]:
    async with ctx.engine.connect() as connection:
        artifact_sha = await connection.scalar(
            text(
                "SELECT checksum FROM artifact_versions WHERE tenant_id = :tenant "
                "AND artifact_id = :artifact AND version = 1"
            ),
            ctx.ids,
        )
        evidence_sha = await connection.scalar(
            text("SELECT checksum FROM evidence WHERE id = :id AND tenant_id = :tenant"),
            {"id": ctx.ids["knowledge_evidence"], "tenant": ctx.ids["tenant"]},
        )
    sources = [
        {
            "item_key": "receipt.v1",
            "kind": "evidence",
            "evidence_id": str(ctx.ids["knowledge_evidence"]),
            "checksum": evidence_sha,
        }
    ]
    if workspace:
        sources.insert(
            0,
            {
                "item_key": "artifact.v1",
                "kind": "artifact",
                "artifact_id": str(ctx.ids["artifact"]),
                "artifact_version": 1,
                "checksum": artifact_sha,
            },
        )
    return {
        "metadata": {
            "business_key": "knowledge." + uuid4().hex,
            "name": "Real native source references",
            "organization_id": str(ctx.ids["organization"]),
            "workspace_id": str(ctx.ids["workspace"]) if workspace else None,
            "owner_principal_id": str(ctx.ids["owner"]),
            "reason": "pin actual source rows",
        },
        "sources": sources,
    }


async def create(ctx: Context, body: dict[str, Any], key: str | None = None) -> dict[str, Any]:
    response = await ctx.client.post(
        "/api/v1/knowledge-snapshots",
        json=body,
        headers={"Idempotency-Key": key or uuid4().hex},
    )
    assert response.status_code == 201, response.text
    result: dict[str, Any] = response.json()
    assert response.headers["ETag"] == f'"{result["revision"]}"'
    return result


async def test_runtime_role_pins_evidence_without_update_permission(knowledge: Context) -> None:
    ctx = knowledge
    engine = create_async_engine(owned_runtime_url())
    try:
        async with engine.connect() as connection:
            assert await connection.scalar(text("SELECT current_user")) == "gridcrew"
            assert not await connection.scalar(
                text("SELECT has_table_privilege(current_user, 'evidence', 'UPDATE')")
            )
        runtime = ctx.app.state.runtime
        runtime.knowledge = KnowledgeService(
            runtime.authorization, SqlKnowledgeStore.from_engine(engine)
        )
        result = await create(ctx, await payload(ctx))
        assert len(result["snapshot"]["definition"]["items"]) == 2
    finally:
        await engine.dispose()


async def test_real_sources_are_pinned_and_audit_contains_only_receipt(knowledge: Context) -> None:
    ctx = knowledge
    body = await payload(ctx)
    key = uuid4().hex
    row = await create(ctx, body, key)
    before = await facts(ctx)
    assert await create(ctx, body, key) == row and await facts(ctx) == before
    response = await ctx.client.get("/api/v1/knowledge-snapshots/" + row["id"])
    assert response.status_code == 200 and response.json() == row
    listed = await ctx.client.get("/api/v1/knowledge-snapshots", params={"limit": 1})
    assert listed.status_code == 200 and listed.json()["total"] == 1
    items = row["snapshot"]["definition"]["items"]
    assert [item["item_key"] for item in items] == ["artifact.v1", "receipt.v1"]
    async with ctx.engine.connect() as connection:
        count = await connection.scalar(
            text(
                "SELECT count(*) FROM knowledge_snapshot_items WHERE tenant_id = :tenant "
                "AND snapshot_id = :id"
            ),
            {"tenant": ctx.ids["tenant"], "id": UUID(row["id"])},
        )
        assert count == 2
        source_time = await connection.scalar(
            text(
                "SELECT created_at FROM artifact_versions WHERE tenant_id = :tenant "
                "AND artifact_id = :artifact AND version = 1"
            ),
            ctx.ids,
        )
        assert datetime.fromisoformat(items[0]["data_time"]) == source_time
        for table in ("audit_events", "outbox_events"):
            values = await connection.execute(
                text(
                    f'SELECT row_to_json(t)::text FROM "{table}" t '  # noqa: S608 -- fixed names
                    "WHERE tenant_id = :tenant"
                ),
                {"tenant": ctx.ids["tenant"]},
            )
            assert all(
                "receipt.v1" not in value and "artifact.v1" not in value
                for value in values.scalars()
            )


async def test_permissions_and_bad_source_refs_reject_without_business_effects(
    knowledge: Context,
) -> None:
    ctx = knowledge
    body = await payload(ctx)
    row = await create(ctx, body)
    path = "/api/v1/knowledge-snapshots/" + row["id"]
    before = await facts(ctx)
    for who, status in (
        ("knowledge_no_sources", 403),
        ("knowledge_outside", 403),
        ("knowledge_owner", 403),
        ("other", 404),
    ):
        ctx.selected = ctx.actors[who]
        response = await ctx.client.get(path)
        assert response.status_code == status and await facts(ctx) == before
    ctx.selected = ctx.actors["knowledge_no_sources"]
    assert (await ctx.client.get("/api/v1/knowledge-snapshots")).json()["total"] == 0
    response = await ctx.client.post(
        "/api/v1/knowledge-snapshots", json=body, headers={"Idempotency-Key": uuid4().hex}
    )
    assert response.status_code == 403 and await facts(ctx) == before
    ctx.selected = ctx.actors["knowledge_admin"]
    for damaged, status in (
        ({**body["sources"][0], "checksum": "0" * 64}, 503),
        ({**body["sources"][0], "artifact_id": str(uuid4())}, 404),
        ({**body["sources"][0], "artifact_version": 99}, 404),
    ):
        response = await ctx.client.post(
            "/api/v1/knowledge-snapshots",
            json={**body, "sources": [damaged]},
            headers={"Idempotency-Key": uuid4().hex},
        )
        assert response.status_code == status and await facts(ctx) == before
    for org, workspace in (
        (ctx.scopes[1], ctx.scopes[4]),
        (ctx.scopes[0], ctx.scopes[3]),
        (None, None),
    ):
        target = {
            **body,
            "metadata": {
                **body["metadata"],
                "organization_id": str(org) if org else None,
                "workspace_id": str(workspace) if workspace else None,
            },
        }
        response = await ctx.client.post(
            "/api/v1/knowledge-snapshots", json=target, headers={"Idempotency-Key": uuid4().hex}
        )
        assert response.status_code == 422 and await facts(ctx) == before


async def test_current_source_permission_revocation_crops_the_whole_snapshot(
    knowledge: Context,
) -> None:
    ctx = knowledge
    row = await create(ctx, await payload(ctx))
    path = "/api/v1/knowledge-snapshots/" + row["id"]
    ctx.selected = ctx.actors["knowledge_reader"]
    assert (await ctx.client.get(path)).status_code == 200
    async with ctx.engine.begin() as connection:
        await connection.execute(
            text(
                "UPDATE role_assignments SET status = 'disabled', version = version + 1 "
                "WHERE id = :id"
            ),
            {"id": ctx.assignments["knowledge_reader_sources"]},
        )
    before = await facts(ctx)
    assert (await ctx.client.get(path)).status_code == 403
    assert (await ctx.client.get("/api/v1/knowledge-snapshots")).json()["total"] == 0
    assert await facts(ctx) == before


async def test_changed_source_status_blocks_reads_and_new_snapshots(knowledge: Context) -> None:
    ctx = knowledge
    body = await payload(ctx)
    row = await create(ctx, body)
    async with ctx.engine.begin() as connection:
        await connection.execute(
            text(
                "UPDATE artifacts SET status = 'disabled', version = version + 1 "
                "WHERE tenant_id = :tenant AND id = :id"
            ),
            {"tenant": ctx.ids["tenant"], "id": ctx.ids["artifact"]},
        )
    before = await facts(ctx)
    response = await ctx.client.get("/api/v1/knowledge-snapshots/" + row["id"])
    assert response.status_code == 503
    assert (await ctx.client.get("/api/v1/knowledge-snapshots")).json()["total"] == 0
    response = await ctx.client.post(
        "/api/v1/knowledge-snapshots", json=body, headers={"Idempotency-Key": uuid4().hex}
    )
    assert response.status_code == 503 and await facts(ctx) == before


async def test_parallel_creation_has_one_idempotent_snapshot(knowledge: Context) -> None:
    ctx = knowledge
    body = await payload(ctx)
    key = uuid4().hex
    left, right = await asyncio.gather(create(ctx, body, key), create(ctx, body, key))
    assert left == right
    async with ctx.engine.connect() as connection:
        assert (
            await connection.scalar(
                text("SELECT count(*) FROM knowledge_snapshots WHERE tenant_id = :tenant"),
                {"tenant": ctx.ids["tenant"]},
            )
            == 1
        )


async def test_typed_manifest_requires_exact_rows_and_actual_source_time(
    knowledge: Context,
) -> None:
    ctx = knowledge
    original = await create(ctx, await payload(ctx, workspace=False))
    before = await facts(ctx)
    async with ctx.engine.begin() as connection:
        for case in ("missing", "purpose", "time"):
            with pytest.raises(DBAPIError, match="knowledge"):
                async with connection.begin_nested():
                    snapshot = json.loads(json.dumps(original["snapshot"]))
                    identity = uuid4()
                    snapshot["object_id"] = str(identity)
                    item = snapshot["definition"]["items"][0]
                    await connection.execute(
                        text(
                            "INSERT INTO knowledge_snapshots (id, tenant_id, organization_id, "
                            "owner_principal_id, business_key, name, created_by, updated_by) "
                            "VALUES "
                            "(:id, :tenant, :org, :actor, :key, 'manifest test', :actor, :actor)"
                        ),
                        {
                            "id": identity,
                            "tenant": ctx.ids["tenant"],
                            "org": ctx.ids["organization"],
                            "actor": ctx.ids["owner"],
                            "key": "manifest." + identity.hex,
                        },
                    )
                    await connection.execute(
                        text(
                            "INSERT INTO knowledge_snapshot_versions "
                            "(tenant_id, object_id, version, "
                            "snapshot, checksum, created_by) VALUES "
                            "(:tenant, :id, 1, CAST(:body AS jsonb), :sha, :actor)"
                        ),
                        {
                            "tenant": ctx.ids["tenant"],
                            "id": identity,
                            "body": json.dumps(snapshot),
                            "sha": hashlib.sha256(assembly_bytes(snapshot)).hexdigest(),
                            "actor": ctx.ids["owner"],
                        },
                    )
                    if case != "missing":
                        when = datetime.fromisoformat(item["data_time"])
                        if case == "time":
                            when += timedelta(seconds=1)
                        await connection.execute(
                            text(
                                "INSERT INTO knowledge_snapshot_items (tenant_id, snapshot_id, "
                                "snapshot_version, item_key, evidence_id, checksum, data_time, "
                                "read_purpose) VALUES (:tenant, :id, 1, :key, :evidence, :sha, "
                                ":when, :purpose)"
                            ),
                            {
                                "tenant": ctx.ids["tenant"],
                                "id": identity,
                                "key": item["item_key"],
                                "evidence": UUID(item["evidence_id"]),
                                "sha": item["checksum"],
                                "when": when,
                                "purpose": "task_context"
                                if case == "purpose"
                                else item["read_purpose"],
                            },
                        )
                    await connection.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    assert await facts(ctx) == before
    async with ctx.engine.begin() as connection:
        with pytest.raises(DBAPIError, match="immutable"):
            async with connection.begin_nested():
                await connection.execute(
                    text(
                        "UPDATE knowledge_snapshot_items SET "
                        "read_purpose = 'task_context' WHERE snapshot_id = :id"
                    ),
                    {"id": UUID(original["id"])},
                )


async def test_three_methods_authenticate_and_creation_rejects_cross_origin(
    knowledge: Context,
) -> None:
    from gridcrew_api.app import _platform_subject

    ctx = knowledge
    before = await facts(ctx)
    ctx.app.dependency_overrides.pop(_platform_subject)
    for method, path in (
        ("GET", "/api/v1/knowledge-snapshots"),
        ("POST", "/api/v1/knowledge-snapshots"),
        ("GET", f"/api/v1/knowledge-snapshots/{uuid4()}"),
    ):
        response = await ctx.client.request(
            method, path, json={}, headers={"Idempotency-Key": uuid4().hex}
        )
        assert response.status_code == 401 and await facts(ctx) == before
    ctx.client.cookies.set("gridcrew_session", "untrusted")
    try:
        response = await ctx.client.post(
            "/api/v1/knowledge-snapshots",
            json={},
            headers={"Origin": "https://outside.invalid", "Idempotency-Key": uuid4().hex},
        )
        assert response.status_code == 403 and await facts(ctx) == before
    finally:
        ctx.client.cookies.clear()


async def test_org_knowledge_selection_reauthorizes_sources_on_draft_read(
    knowledge: Context,
) -> None:
    ctx = knowledge
    row = await create(ctx, await payload(ctx, workspace=False))
    draft = await create_draft(ctx)
    ref = {key: row["snapshot"][key] for key in ("kind", "object_id", "version", "scope")}
    ref.update(checksum=row["checksum"], schema_version=1)
    path = f"/api/v1/employee-assembly-drafts/{draft['snapshot']['draft_id']}"
    response = await ctx.client.patch(
        path,
        json={
            "content": {**draft["snapshot"]["content"], "knowledge": [ref]},
            "reason": "pin real knowledge",
        },
        headers={"If-Match": "1", "Idempotency-Key": uuid4().hex},
    )
    assert response.status_code == 200, response.text
    assert (await ctx.client.get(path)).status_code == 200
    async with ctx.engine.begin() as connection:
        await actor(
            connection,
            ctx.ids,
            (Action.KNOWLEDGE_SNAPSHOT_READ.value, Action.KNOWLEDGE_SNAPSHOT_MANAGE.value),
            principal=ctx.ids["owner"],
        )
        await connection.execute(
            text(
                "UPDATE role_assignments SET status = 'disabled', version = version + 1 "
                "WHERE tenant_id = :tenant AND id = :id"
            ),
            {"tenant": ctx.ids["tenant"], "id": ctx.assignments["knowledge_admin"]},
        )
    before = await facts(ctx)
    assert (await ctx.client.get(path)).status_code == 403 and await facts(ctx) == before


async def test_typed_history_cannot_lose_manifest_protection_by_downgrade(
    knowledge: Context,
) -> None:
    ctx = knowledge
    row = await create(ctx, await payload(ctx))
    before = await facts(ctx)
    with pytest.raises(Exception, match="cannot discard typed knowledge manifest protection"):
        async with ctx.engine.begin() as connection:
            await connection.run_sync(
                lambda sync: run_downgrade_guard(sync, "0020_m3_knowledge_manifest")
            )
    async with ctx.engine.connect() as connection:
        assert await connection.scalar(text("SELECT version_num FROM alembic_version")) == (M3_HEAD)
        assert (
            await connection.scalar(
                text(
                    "SELECT count(*) FROM pg_trigger WHERE tgname = 'trg_knowledge_items_manifest'"
                )
            )
            == 1
        )
    assert await facts(ctx) == before
    assert (await ctx.client.get("/api/v1/knowledge-snapshots/" + row["id"])).status_code == 200


async def test_historical_knowledge_pin_and_replay_survive_new_current_version(
    knowledge: Context,
) -> None:
    ctx = knowledge
    body = await payload(ctx, workspace=False)
    key = uuid4().hex
    original = await create(ctx, body, key)
    draft = await create_draft(ctx)
    ref = {name: original["snapshot"][name] for name in ("kind", "scope", "object_id", "version")}
    ref.update(checksum=original["checksum"], schema_version=1)
    current = json.loads(json.dumps(original["snapshot"]))
    current["version"] = 2
    current["definition"]["name"] = "New current knowledge version"
    async with ctx.engine.begin() as connection:
        parameters = {
            "tenant": ctx.ids["tenant"],
            "id": UUID(original["id"]),
            "actor": ctx.ids["owner"],
            "body": json.dumps(current),
            "sha": hashlib.sha256(assembly_bytes(current)).hexdigest(),
        }
        await connection.execute(
            text(
                "INSERT INTO knowledge_snapshot_versions (tenant_id, object_id, version, snapshot, "
                "checksum, created_by) VALUES (:tenant, :id, 2, CAST(:body AS jsonb), :sha, :actor)"
            ),
            parameters,
        )
        item = current["definition"]["items"][0]
        await connection.execute(
            text(
                "INSERT INTO knowledge_snapshot_items (tenant_id, snapshot_id, snapshot_version, "
                "item_key, evidence_id, checksum, data_time, read_purpose) VALUES "
                "(:tenant, :id, 2, :key, :evidence, :sha, :when, :purpose)"
            ),
            {
                "tenant": ctx.ids["tenant"],
                "id": UUID(original["id"]),
                "key": item["item_key"],
                "evidence": UUID(item["evidence_id"]),
                "sha": item["checksum"],
                "when": datetime.fromisoformat(item["data_time"]),
                "purpose": item["read_purpose"],
            },
        )
        await connection.execute(
            text(
                "UPDATE knowledge_snapshots SET current_version=2, revision=revision+1 "
                "WHERE tenant_id=:tenant AND id=:id"
            ),
            parameters,
        )
    before = await facts(ctx)
    replay = await create(ctx, body, key)
    assert replay["snapshot"] == original["snapshot"] and replay["checksum"] == original["checksum"]
    assert await facts(ctx) == before
    latest = await ctx.client.get("/api/v1/knowledge-snapshots/" + original["id"])
    assert latest.status_code == 200 and latest.json()["snapshot"]["version"] == 2
    path = f"/api/v1/employee-assembly-drafts/{draft['snapshot']['draft_id']}"
    response = await ctx.client.patch(
        path,
        json={
            "content": {**draft["snapshot"]["content"], "knowledge": [ref]},
            "reason": "keep immutable original knowledge pin",
        },
        headers={"If-Match": "1", "Idempotency-Key": uuid4().hex},
    )
    assert response.status_code == 200, response.text
    resumed = await ctx.client.get(path)
    assert resumed.status_code == 200 and resumed.json()["snapshot"]["content"]["knowledge"] == [
        ref
    ]


async def test_scope_denial_precedes_parsing_other_organization_legacy_body(
    knowledge: Context,
) -> None:
    ctx = knowledge
    await create(ctx, await payload(ctx))
    identity = uuid4()
    async with ctx.engine.begin() as connection:
        parameters = {
            "id": identity,
            "tenant": ctx.ids["tenant"],
            "org": ctx.scopes[1],
            "actor": ctx.ids["owner"],
            "key": "legacy." + identity.hex,
        }
        await connection.execute(
            text(
                "INSERT INTO knowledge_snapshots "
                "(id, tenant_id, organization_id, owner_principal_id, "
                "business_key, name, created_by, updated_by) VALUES "
                "(:id, :tenant, :org, :actor, :key, 'Unparsed legacy body', :actor, :actor)"
            ),
            parameters,
        )
        await connection.execute(
            text(
                "INSERT INTO knowledge_snapshot_versions (tenant_id, object_id, version, snapshot, "
                "checksum, created_by) VALUES (:tenant, :id, 1, '{}', :sha, :actor)"
            ),
            {**parameters, "sha": hashlib.sha256(assembly_bytes({})).hexdigest()},
        )
        await connection.execute(
            text(
                "UPDATE knowledge_snapshots SET current_version=1 "
                "WHERE tenant_id=:tenant AND id=:id"
            ),
            parameters,
        )
    ctx.selected = ctx.actors["knowledge_org_reader"]
    before = await facts(ctx)
    response = await ctx.client.get("/api/v1/knowledge-snapshots/" + str(identity))
    assert response.status_code == 403 and await facts(ctx) == before
    response = await ctx.client.get("/api/v1/knowledge-snapshots")
    assert response.status_code == 200 and response.json()["total"] == 1
    assert all(item["id"] != str(identity) for item in response.json()["items"])
    assert await facts(ctx) == before
