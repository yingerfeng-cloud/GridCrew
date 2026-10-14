"""Real SQL grants/transactions behind ASGI; trusted test subjects are not OIDC proof."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, replace
from types import SimpleNamespace
from typing import cast
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI, Request
from gridcrew_api.app import _platform_subject, create_app
from gridcrew_api.registry_catalog import server_deployment_catalog
from gridcrew_api.runtime import ApiRuntime
from gridcrew_application.authorization import AuthenticationMethod
from gridcrew_application.execution import BUILTIN_TASK_INPUT_SCHEMA, BUILTIN_TASK_OUTPUT_SCHEMA
from gridcrew_application.platform import AuthorizationSubject
from gridcrew_application.policy import Action, AuthorizationService, policy_checksum
from gridcrew_application.registry import RegistryService
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum
from gridcrew_observability import create_noop_observability
from gridcrew_persistence.authorization import SqlAuthorizationReader, SqlSecurityAuditWriter
from gridcrew_persistence.registry import SqlRegistryStore
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from scripts.generate_openapi import generated_settings
from tests.integration.test_m2_task_delivery import _seed_task_source
from tests.integration.test_m3_registry_migrations import M3_HEAD, migrate, owned_url

ROUTES = ("skills", "workflow-definitions", "tools", "connectors")
NAMES = ("skill", "workflow_definition", "tool", "connector")
REGISTRY_ACTIONS = tuple(
    f"{kind}:{operation}" for kind in NAMES for operation in ("read", "manage", "test", "publish")
)
READ_ACTIONS = tuple(f"{kind}:read" for kind in NAMES)
BUSINESS_TABLES = (
    "skills",
    "skill_versions",
    "workflow_definitions",
    "workflow_definition_versions",
    "tools",
    "tool_versions",
    "connectors",
    "connector_versions",
    "audit_events",
    "outbox_events",
    "tasks",
    "temporal_dispatch_records",
    "employee_releases",
    "artifact_versions",
    "evidence",
)


async def actor(
    connection: AsyncConnection,
    ids: dict[str, UUID],
    actions: tuple[str, ...],
    *,
    scope: str = "tenant",
    org: UUID | None = None,
    workspace: UUID | None = None,
    conditions: Mapping[str, object] | None = None,
    principal: UUID | None = None,
) -> tuple[AuthorizationSubject, UUID]:
    principal = principal or uuid4()
    if principal != ids["owner"]:
        await connection.execute(
            text(
                "INSERT INTO principals (id, actor_type, status, display_name, version) "
                "VALUES (:id, 'human', 'active', 'M3 scoped fixture', 1)"
            ),
            {"id": principal},
        )
        await connection.execute(
            text(
                "INSERT INTO tenant_memberships (id, tenant_id, principal_id, created_by, "
                "updated_by) VALUES (:id, :tenant, :principal, :system, :system)"
            ),
            {
                "id": uuid4(),
                "tenant": ids["tenant"],
                "principal": principal,
                "system": ids["system"],
            },
        )
    role, policy, assignment = uuid4(), uuid4(), uuid4()
    values = {
        "role": role,
        "policy": policy,
        "assignment": assignment,
        "tenant": ids["tenant"],
        "principal": principal,
        "system": ids["system"],
        "key": f"m3-{role}",
    }
    await connection.execute(
        text(
            "INSERT INTO access_roles (id, tenant_id, business_key, name, created_by, "
            "updated_by) VALUES (:role, :tenant, :key, 'M3 fixture role', :system, "
            ":system)"
        ),
        values,
    )
    await connection.execute(
        text(
            "INSERT INTO permission_policies (id, tenant_id, business_key, created_by, "
            "updated_by) VALUES (:policy, :tenant, :key, :system, :system)"
        ),
        values,
    )
    conditions = dict(conditions or {})
    await connection.execute(
        text(
            "INSERT INTO permission_policy_versions (tenant_id, policy_id, version, "
            "effect, actions, conditions, schema_version, checksum, created_by) VALUES "
            "(:tenant, :policy, 1, 'allow', CAST(:actions AS jsonb), CAST(:conditions AS"
            " jsonb), 1, :checksum, :system)"
        ),
        {
            **values,
            "actions": json.dumps(actions),
            "conditions": json.dumps(conditions),
            "checksum": policy_checksum(effect="allow", actions=actions, conditions=conditions),
        },
    )
    await connection.execute(
        text(
            "UPDATE permission_policies SET current_version = 1 WHERE tenant_id = "
            ":tenant AND id = :policy"
        ),
        values,
    )
    await connection.execute(
        text(
            "INSERT INTO role_policy_bindings (tenant_id, role_id, policy_id, "
            "policy_version, created_by) VALUES (:tenant, :role, :policy, 1, :system)"
        ),
        values,
    )
    await connection.execute(
        text(
            "INSERT INTO role_assignments (id, tenant_id, principal_id, role_id, "
            "scope_type, organization_id, workspace_id, created_by, updated_by) VALUES "
            "(:assignment, :tenant, :principal, :role, :scope, :org, :workspace, "
            ":system, :system)"
        ),
        {**values, "scope": scope, "org": org, "workspace": workspace},
    )
    return AuthorizationSubject(
        principal,
        ActorType.HUMAN,
        AuthenticationMethod.TRUSTED_SYSTEM,
        ids["tenant"],
        "m3-registry-owned-fixture",
        str(uuid4()),
        "a" * 32,
    ), assignment


async def topology(
    connection: AsyncConnection, ids: dict[str, UUID]
) -> tuple[UUID, UUID, UUID, UUID, UUID, UUID]:
    org_b, a2, b1, b2 = (uuid4() for _ in range(4))
    await connection.execute(
        text(
            "INSERT INTO organizations (id, tenant_id, business_key, name, created_by, "
            "updated_by) VALUES (:id, :tenant, 'm3-second', 'M3 second org', :system, "
            ":system)"
        ),
        {**ids, "id": org_b},
    )
    for workspace, org in [(a2, ids["organization"]), (b1, org_b), (b2, org_b)]:
        await connection.execute(
            text(
                "INSERT INTO workspaces (id, tenant_id, organization_id, business_key, name,"
                " created_by, updated_by) VALUES (:id, :tenant, :org, :key, 'M3 scope "
                "fixture', :system, :system)"
            ),
            {**ids, "id": workspace, "org": org, "key": f"m3-{workspace}"},
        )
    return ids["organization"], org_b, ids["workspace"], a2, b1, b2


@dataclass
class Context:
    engine: AsyncEngine
    client: httpx.AsyncClient
    app: FastAPI
    selected: AuthorizationSubject
    actors: dict[str, AuthorizationSubject]
    assignments: dict[str, UUID]
    ids: dict[str, UUID]
    other: dict[str, UUID]
    scopes: tuple[UUID, UUID, UUID, UUID, UUID, UUID]

    async def create(
        self,
        route: str,
        org: UUID | None = None,
        workspace: UUID | None = None,
        *,
        owner: UUID | None = None,
    ) -> dict[str, object]:
        response = await self.client.post(
            "/api/v1/" + route,
            json={
                "business_key": "m3-" + uuid4().hex,
                "name": "M3 capability fixture",
                "organization_id": str(org) if org else None,
                "workspace_id": str(workspace) if workspace else None,
                "owner_principal_id": str(owner or self.ids["owner"]),
                "reason": "owned SQL/ASGI authoring test",
            },
            headers={"Idempotency-Key": uuid4().hex},
        )
        assert response.status_code == 201, response.text
        return cast(dict[str, object], response.json())

    async def facts(self) -> str:
        values = {}
        async with self.engine.connect() as connection:
            for table in BUSINESS_TABLES:
                result = await connection.execute(
                    text(
                        f'SELECT row_to_json(t)::text FROM "{table}" t '  # noqa: S608 -- fixed table allowlist
                        "WHERE tenant_id IN (:tenant, :other)"
                    ),
                    {"tenant": self.ids["tenant"], "other": self.other["tenant"]},
                )
                values[table] = sorted(result.scalars())
        return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


@pytest.fixture
async def context() -> AsyncIterator[Context]:
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    ids, _ = await _seed_task_source(engine)
    other, _ = await _seed_task_source(engine)
    actors = {}
    assignments = {}
    async with engine.begin() as connection:
        scopes = await topology(connection, ids)
        await topology(connection, other)
        definitions = [
            ("admin", REGISTRY_ACTIONS, "tenant", None, None, {}, ids["owner"]),
            ("org", REGISTRY_ACTIONS, "organization", scopes[0], None, {}, None),
            ("workspace", REGISTRY_ACTIONS, "workspace", None, scopes[2], {}, None),
            ("readonly", READ_ACTIONS, "workspace", None, scopes[2], {}, None),
            (
                "owner",
                REGISTRY_ACTIONS,
                "workspace",
                None,
                scopes[2],
                {"resource_owner": "actor"},
                None,
            ),
        ]
        for name, actions, scope, org, workspace, conditions, principal in definitions:
            actors[name], assignments[name] = await actor(
                connection,
                ids,
                actions,
                scope=scope,
                org=org,
                workspace=workspace,
                conditions=conditions,
                principal=principal,
            )
        actors["other"], assignments["other"] = await actor(
            connection, other, REGISTRY_ACTIONS, principal=other["owner"]
        )
    authorization = AuthorizationService(
        SqlAuthorizationReader.from_engine(engine), SqlSecurityAuditWriter.from_engine(engine)
    )
    registry = RegistryService(
        authorization, SqlRegistryStore.from_engine(engine), server_deployment_catalog()
    )
    runtime = SimpleNamespace(
        registry=registry,
        authorization=authorization,
        observability=create_noop_observability(),
        authentication=None,
    )
    app = create_app(generated_settings(), runtime_override=cast(ApiRuntime, runtime))
    app.state.runtime = runtime
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")
    result = Context(engine, client, app, actors["admin"], actors, assignments, ids, other, scopes)

    async def trusted_fixture_subject(request: Request) -> AuthorizationSubject:
        return replace(
            result.selected,
            correlation_id=request.state.correlation_id,
            trace_id=request.state.trace_id,
            trace_parent=getattr(request.state, "trace_parent", None),
        )

    app.dependency_overrides[_platform_subject] = trusted_fixture_subject
    yield result
    await client.aclose()
    await engine.dispose()


def workflow_payload() -> dict[str, object]:
    return {
        "expected_current_version": 0,
        "name": "Existing M2 workflow contract",
        "binding_id": "gridcrew.m2.file_verify.workflow.v1",
        "schemas": {
            "schema_version": 1,
            "input_schema_json": json.dumps(dict(BUILTIN_TASK_INPUT_SCHEMA)),
            "output_schema_json": json.dumps(dict(BUILTIN_TASK_OUTPUT_SCHEMA)),
            "input_schema_checksum": payload_checksum(dict(BUILTIN_TASK_INPUT_SCHEMA)),
            "output_schema_checksum": payload_checksum(dict(BUILTIN_TASK_OUTPUT_SCHEMA)),
        },
        "governance": {
            "summary": "Real packaged workflow; authoring is not execution qualification",
            "required_actions": [Action.ARTIFACT_READ.value],
        },
        "dependencies": [],
        "reason": "owned authoring test",
    }


@pytest.mark.integration
@pytest.mark.parametrize("route", ROUTES)
async def test_registry_crud_scopes_cursor_and_rejection_has_no_business_effect(
    context: Context, route: str
) -> None:
    org_a, org_b, a1, a2, b1, b2 = context.scopes
    records = [
        await context.create(route, org, workspace)
        for org, workspace in [(org_a, a1), (org_a, a2), (org_b, b1), (org_b, b2)]
    ]
    base = "/api/v1/" + route
    for actor_name, visible in [("admin", 4), ("org", 2), ("workspace", 1), ("readonly", 1)]:
        context.selected = context.actors[actor_name]
        response = await context.client.get(base)
        assert response.status_code == 200 and response.json()["total"] == visible
        assert len(response.json()["items"]) == visible
    context.selected = context.actors["workspace"]
    target = records[2]["id"]
    before = await context.facts()
    for method, suffix, body in [
        ("GET", f"/{target}", None),
        ("PATCH", f"/{target}", {"name": "denied", "reason": "outside org"}),
        ("GET", f"/{target}/versions", None),
        ("GET", f"/{target}/versions/1", None),
        ("POST", f"/{target}/versions", workflow_payload()),
        ("POST", f"/{target}/disable", {"reason": "denied"}),
        ("POST", f"/{target}/versions/1/tests", {"reason": "denied"}),
        ("POST", f"/{target}/versions/1/publications", {"reason": "denied"}),
    ]:
        response = await context.client.request(
            method,
            base + suffix,
            json=body,
            headers={"Idempotency-Key": uuid4().hex, "If-Match": "1"},
        )
        assert response.status_code == 403, response.text
        assert await context.facts() == before
    # Creation checks its real target scope, even though no object ID exists yet.
    response = await context.client.post(
        base,
        json={
            "business_key": "denied-target",
            "name": "denied",
            "organization_id": str(org_b),
            "workspace_id": str(b1),
            "owner_principal_id": str(context.ids["owner"]),
            "reason": "denied",
        },
        headers={"Idempotency-Key": uuid4().hex},
    )
    assert response.status_code == 403 and await context.facts() == before
    # A workspace grant cannot be widened to organization or tenant scope.
    for org in [org_a, None]:
        response = await context.client.post(
            base,
            json={
                "business_key": "denied-broader",
                "name": "denied",
                "organization_id": str(org) if org else None,
                "owner_principal_id": str(context.ids["owner"]),
                "reason": "denied",
            },
            headers={"Idempotency-Key": uuid4().hex},
        )
        assert response.status_code == 403 and await context.facts() == before
    context.selected = context.actors["readonly"]
    response = await context.client.patch(
        base + f"/{records[0]['id']}",
        json={"name": "denied", "reason": "no manage"},
        headers={"Idempotency-Key": uuid4().hex, "If-Match": "1"},
    )
    assert response.status_code == 403 and await context.facts() == before
    context.selected = context.actors["other"]
    response = await context.client.get(base + f"/{records[0]['id']}")
    assert response.status_code == 404 and await context.facts() == before
    context.selected = context.actors["admin"]
    page = await context.client.get(base, params={"limit": 1})
    cursor = page.json()["next_cursor"]
    assert cursor and len(page.json()["items"]) == 1
    next_page = await context.client.get(base, params={"limit": 1, "cursor": cursor})
    assert next_page.status_code == 200 and next_page.json()["items"] != page.json()["items"]
    context.selected = context.actors["workspace"]
    assert (await context.client.get(base, params={"cursor": cursor})).status_code == 422
    context.selected = context.actors["admin"]
    updated = await context.client.patch(
        base + f"/{records[0]['id']}",
        json={"name": "M3 changed", "reason": "positive update"},
        headers={"Idempotency-Key": uuid4().hex, "If-Match": '"1"'},
    )
    assert updated.status_code == 200 and updated.headers["etag"] == '"2"'
    before = await context.facts()
    stale = await context.client.patch(
        base + f"/{records[0]['id']}",
        json={"name": "stale", "reason": "CAS"},
        headers={"Idempotency-Key": uuid4().hex, "If-Match": "1"},
    )
    assert stale.status_code == 409 and await context.facts() == before
    disabled = await context.client.post(
        base + f"/{records[0]['id']}/disable",
        json={"reason": "positive disable"},
        headers={"Idempotency-Key": uuid4().hex, "If-Match": "2"},
    )
    assert disabled.status_code == 200 and disabled.json()["status"] == "disabled"


@pytest.mark.integration
async def test_real_workflow_binding_version_idempotency_unready_and_field_guards(
    context: Context,
) -> None:
    org, _, workspace, *_ = context.scopes
    record = await context.create("workflow-definitions", org, workspace)
    base = f"/api/v1/workflow-definitions/{record['id']}"
    key = uuid4().hex
    payload = workflow_payload()
    response = await context.client.post(
        base + "/versions", json=payload, headers={"Idempotency-Key": key, "If-Match": "1"}
    )
    assert response.status_code == 201, response.text
    assert (
        response.json()["snapshot"]["definition"]["workflow_type"] == "DigitalEmployeeTaskWorkflow"
    )
    before = await context.facts()
    duplicate = await context.client.post(
        base + "/versions", json=payload, headers={"Idempotency-Key": key, "If-Match": "1"}
    )
    assert (
        duplicate.status_code == 201
        and duplicate.json() == response.json()
        and await context.facts() == before
    )
    for path in ["/versions", "/versions/1"]:
        assert (await context.client.get(base + path)).status_code == 200
    for operation in ["tests", "publications"]:
        result = await context.client.post(
            base + f"/versions/1/{operation}",
            json={"reason": "runtime not ready"},
            headers={"Idempotency-Key": uuid4().hex},
        )
        assert (
            result.status_code == 503 and result.json()["error"]["code"] == "GC-REGISTRY-NOT-READY"
        )
        assert await context.facts() == before
    changed = {**payload, "name": "different"}
    result = await context.client.post(
        base + "/versions", json=changed, headers={"Idempotency-Key": key, "If-Match": "1"}
    )
    assert result.status_code == 409 and await context.facts() == before
    illegal_fields: list[dict[str, object]] = [
        {"passed": True},
        {"authorization_allowed": True},
        {"implementation_digest": "a" * 64},
        {"tenant_id": str(context.other["tenant"])},
        {"api_key": "test-secret-only"},
    ]
    for illegal in illegal_fields:
        result = await context.client.post(
            base + "/versions",
            json={**payload, **illegal},
            headers={"Idempotency-Key": uuid4().hex, "If-Match": "2"},
        )
        assert result.status_code == 422 and await context.facts() == before
        assert "test-secret-only" not in result.text
    bad = {**payload, "expected_current_version": 1, "binding_id": "client.invented.binding"}
    result = await context.client.post(
        base + "/versions", json=bad, headers={"Idempotency-Key": uuid4().hex, "If-Match": "2"}
    )
    assert result.status_code == 422 and await context.facts() == before


def dependency_from_view(value: dict[str, object]) -> dict[str, object]:
    snapshot = cast(dict[str, object], value["snapshot"])
    definition = cast(dict[str, object], snapshot["definition"])
    return {
        "reference": {
            "kind": snapshot["kind"],
            "scope": snapshot["scope"],
            "object_id": snapshot["object_id"],
            "version": snapshot["version"],
            "checksum": value["checksum"],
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


@pytest.mark.integration
async def test_dependency_read_authorization_owner_change_and_disable_guards(
    context: Context,
) -> None:
    org, _, workspace, *_ = context.scopes
    child = await context.create("workflow-definitions", org, workspace)
    child_url = f"/api/v1/workflow-definitions/{child['id']}"
    child_version = await context.client.post(
        child_url + "/versions",
        json=workflow_payload(),
        headers={"Idempotency-Key": uuid4().hex, "If-Match": "1"},
    )
    assert child_version.status_code == 201
    dependency = dependency_from_view(cast(dict[str, object], child_version.json()))
    context.selected = context.actors["owner"]
    parent = await context.create(
        "workflow-definitions", org, workspace, owner=context.selected.principal_id
    )
    parent_url = f"/api/v1/workflow-definitions/{parent['id']}"
    before = await context.facts()
    response = await context.client.post(
        parent_url + "/versions",
        json={**workflow_payload(), "dependencies": [dependency]},
        headers={"Idempotency-Key": uuid4().hex, "If-Match": "1"},
    )
    assert response.status_code == 403 and await context.facts() == before
    response = await context.client.patch(
        parent_url,
        json={
            "owner_principal_id": str(context.ids["owner"]),
            "reason": "cannot hand out ownership",
        },
        headers={"Idempotency-Key": uuid4().hex, "If-Match": "1"},
    )
    assert response.status_code == 403 and await context.facts() == before
    context.selected = context.actors["admin"]
    response = await context.client.post(
        parent_url + "/versions",
        json={**workflow_payload(), "dependencies": [dependency]},
        headers={"Idempotency-Key": uuid4().hex, "If-Match": "1"},
    )
    assert response.status_code == 201, response.text
    assert (
        await context.client.post(
            child_url + "/disable",
            json={"reason": "dependency revoked"},
            headers={"Idempotency-Key": uuid4().hex, "If-Match": "2"},
        )
    ).status_code == 200
    before = await context.facts()
    response = await context.client.post(
        parent_url + "/versions",
        json={**workflow_payload(), "expected_current_version": 1, "dependencies": [dependency]},
        headers={"Idempotency-Key": uuid4().hex, "If-Match": "2"},
    )
    assert response.status_code == 422 and await context.facts() == before
    # Immutable historical versions remain readable; this grants no execution rights.
    assert (await context.client.get(parent_url + "/versions/1")).status_code == 200


@pytest.mark.integration
async def test_replayed_metadata_creates_no_extra_audit_or_outbox(context: Context) -> None:
    org, _, workspace, *_ = context.scopes
    body = {
        "business_key": "idempotent-" + uuid4().hex,
        "name": "replayed metadata",
        "organization_id": str(org),
        "workspace_id": str(workspace),
        "owner_principal_id": str(context.ids["owner"]),
        "reason": "same operation",
    }
    headers = {"Idempotency-Key": uuid4().hex}
    responses = await asyncio.gather(
        *[context.client.post("/api/v1/tools", json=body, headers=headers) for _ in range(2)]
    )
    assert all(response.status_code == 201 for response in responses)
    assert responses[0].json() == responses[1].json()
    object_id = responses[0].json()["id"]
    async with context.engine.connect() as connection:
        for table, column in [("audit_events", "object_id"), ("outbox_events", "aggregate_id")]:
            count = await connection.scalar(
                text(f"SELECT count(*) FROM {table} WHERE {column} = :id"),  # noqa: S608 -- fixed allowlist
                {"id": UUID(object_id)},
            )
            assert count == 1
    before = await context.facts()
    conflicting = await context.client.post(
        "/api/v1/tools", json={**body, "name": "different"}, headers=headers
    )
    assert conflicting.status_code == 409 and await context.facts() == before


@pytest.mark.integration
async def test_corrupt_stored_version_is_detected_without_exporting_its_body(
    context: Context,
) -> None:
    org, _, workspace, *_ = context.scopes
    record = await context.create("workflow-definitions", org, workspace)
    url = f"/api/v1/workflow-definitions/{record['id']}"
    created = await context.client.post(
        url + "/versions",
        json=workflow_payload(),
        headers={"Idempotency-Key": uuid4().hex, "If-Match": "1"},
    )
    assert created.status_code == 201
    body = created.json()["snapshot"]
    body["version"] = 2
    body["definition"]["details"]["summary"] = "corruption-sentinel-not-for-export"
    async with context.engine.begin() as connection:
        await connection.execute(
            text(
                "INSERT INTO workflow_definition_versions "
                "(tenant_id, object_id, version, snapshot, checksum, created_by) "
                "VALUES (:tenant, :id, 2, CAST(:body AS jsonb), :sha, :actor)"
            ),
            {
                "tenant": context.ids["tenant"],
                "id": UUID(str(record["id"])),
                "body": json.dumps(body),
                "sha": "f" * 64,
                "actor": context.ids["owner"],
            },
        )
    before = await context.facts()
    response = await context.client.get(url + "/versions/2")
    assert (
        response.status_code == 500
        and response.json()["error"]["code"] == "GC-REGISTRY-SNAPSHOT-INVALID"
    )
    assert "corruption-sentinel" not in response.text and await context.facts() == before


@pytest.mark.integration
async def test_membership_and_owner_revocation_and_concurrent_cas(context: Context) -> None:
    org, _, workspace, *_ = context.scopes
    record = await context.create("skills", org, workspace)
    base = f"/api/v1/skills/{record['id']}"
    responses = await asyncio.gather(
        *[
            context.client.patch(
                base,
                json={"name": name, "reason": "concurrent CAS"},
                headers={"Idempotency-Key": uuid4().hex, "If-Match": "1"},
            )
            for name in ["first", "second"]
        ]
    )
    assert sorted(response.status_code for response in responses) == [200, 409]
    context.selected = context.actors["owner"]
    before = await context.facts()
    assert (await context.client.get(base)).status_code == 403
    assert await context.facts() == before
    context.selected = context.actors["workspace"]
    async with context.engine.begin() as connection:
        await connection.execute(
            text(
                "UPDATE role_assignments SET status = 'disabled', version = version+1 WHERE id=:id"
            ),
            {"id": context.assignments["workspace"]},
        )
    before = await context.facts()
    assert (await context.client.get(base)).status_code == 403
    assert (await context.client.get("/api/v1/skills")).status_code == 403
    assert await context.facts() == before
    context.selected = context.actors["admin"]
    async with context.engine.begin() as connection:
        await connection.execute(
            text(
                "UPDATE tenant_memberships SET status='disabled', version=version+1 WHERE "
                "tenant_id=:tenant AND principal_id=:principal"
            ),
            {"tenant": context.ids["tenant"], "principal": context.ids["owner"]},
        )
    before = await context.facts()
    assert (await context.client.get(base)).status_code == 403 and await context.facts() == before


@pytest.mark.integration
async def test_all_registry_families_authentication_and_browser_mutation_preconditions(
    context: Context,
) -> None:
    org, _, workspace, *_ = context.scopes
    records = {route: await context.create(route, org, workspace) for route in ROUTES}
    context.app.dependency_overrides.pop(_platform_subject)
    before = await context.facts()
    # Prepared M3 history authentication checks; native execution remains deferred.
    task_path = f"/api/v1/tasks/{uuid4()}/model-calls"
    for path in (task_path, task_path + f"/{uuid4()}/receipts"):
        response = await context.client.get(path)
        assert response.status_code == 401 and await context.facts() == before
    for route, record in records.items():
        base = "/api/v1/" + route
        creation = {
            "business_key": "unauthenticated",
            "name": "unauthenticated",
            "organization_id": str(org),
            "workspace_id": str(workspace),
            "owner_principal_id": str(context.ids["owner"]),
            "reason": "authentication guard",
        }
        operations = [
            ("GET", base, None),
            ("GET", base + "/implementations", None),
            ("POST", base, creation),
            ("GET", base + f"/{record['id']}", None),
            ("PATCH", base + f"/{record['id']}", {"name": "denied", "reason": "auth"}),
            ("GET", base + f"/{record['id']}/versions", None),
            ("POST", base + f"/{record['id']}/versions", workflow_payload()),
            ("GET", base + f"/{record['id']}/versions/1", None),
            ("POST", base + f"/{record['id']}/disable", {"reason": "auth"}),
            ("POST", base + f"/{record['id']}/versions/1/tests", {"reason": "auth"}),
            ("POST", base + f"/{record['id']}/versions/1/publications", {"reason": "auth"}),
        ]
        for method, url, body in operations:
            response = await context.client.request(
                method, url, json=body, headers={"Idempotency-Key": uuid4().hex, "If-Match": "1"}
            )
            assert response.status_code == 401, response.text
            assert await context.facts() == before
    context.client.cookies.set(
        context.app.state.settings.session_cookie_name, "invalid-owned-fixture-session"
    )
    url = f"/api/v1/skills/{records['skills']['id']}"
    for headers in [
        {"If-Match": "1", "Idempotency-Key": uuid4().hex},
        {
            "If-Match": "1",
            "Idempotency-Key": uuid4().hex,
            "Origin": "https://evil.example.invalid",
            "X-CSRF-Token": "test-placeholder",
        },
    ]:
        response = await context.client.patch(
            url, json={"name": "denied", "reason": "browser guard"}, headers=headers
        )
        assert response.status_code == 403 and await context.facts() == before


@pytest.mark.integration
@pytest.mark.parametrize("route", ROUTES)
async def test_implementation_catalog_target_scope_manage_and_revocation_no_business_effect(
    context: Context, route: str
) -> None:
    """Prepared native cases; run only with the explicitly owned PostgreSQL fixture."""
    org_a, org_b, space_a, _, space_b, *_ = context.scopes
    url = f"/api/v1/{route}/implementations"
    query = {"organization_id": str(org_a), "workspace_id": str(space_a)}
    before = await context.facts()
    for actor_name in ("admin", "org", "workspace", "owner"):
        context.selected = context.actors[actor_name]
        response = await context.client.get(url, params=query)
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        assert response.json()["total"] > 0
        assert all(
            item["availability"] == "packaged_runtime_unverified"
            for item in response.json()["items"]
        )
        assert await context.facts() == before
    for actor_name, target in (
        ("readonly", query),
        ("other", query),
        ("workspace", {"organization_id": str(org_b), "workspace_id": str(space_b)}),
        ("workspace", {"organization_id": str(org_a)}),
    ):
        context.selected = context.actors[actor_name]
        response = await context.client.get(url, params=target)
        assert response.status_code in {403, 404}, response.text
        assert "binding_id" not in response.text and await context.facts() == before
    context.selected = context.actors["workspace"]
    async with context.engine.begin() as connection:
        await connection.execute(
            text(
                "UPDATE role_assignments SET status = 'disabled', version = version + 1 "
                "WHERE id = :id"
            ),
            {"id": context.assignments["workspace"]},
        )
    response = await context.client.get(url, params=query)
    assert response.status_code == 403 and "binding_id" not in response.text
    assert await context.facts() == before


@pytest.mark.integration
async def test_packaged_document_connector_has_real_registry_version_binding(
    context: Context,
) -> None:
    from gridcrew_contracts.document_connector import DocumentReadInput, DocumentReadOutput
    from gridcrew_tool_gateway.document_connector import document_connector_binding

    binding = document_connector_binding()
    parent = await context.create("connectors", context.scopes[0])
    input_schema = DocumentReadInput.model_json_schema()
    output_schema = DocumentReadOutput.model_json_schema()
    response = await context.client.post(
        f"/api/v1/connectors/{parent['id']}/versions",
        json={
            "expected_current_version": 0,
            "name": "Packaged read-only synthetic document connector",
            "binding_id": binding.binding_id,
            "schemas": {
                "input_schema_json": json.dumps(input_schema),
                "output_schema_json": json.dumps(output_schema),
                "input_schema_checksum": binding.input_schema_checksum,
                "output_schema_checksum": binding.output_schema_checksum,
            },
            "governance": {
                "summary": "Read pinned synthetic document bytes through the Gateway",
                "risk_level": "low",
                "maximum_autonomy": "L1",
                "forbidden_actions": ["write", "redirect", "arbitrary_endpoint"],
            },
            "reason": "bind actual installed handler and schema",
        },
        headers={"If-Match": "1", "Idempotency-Key": uuid4().hex},
    )
    assert response.status_code == 201, response.text
    definition = response.json()["snapshot"]["definition"]
    assert definition["binding_id"] == binding.binding_id
    assert definition["implementation_digest"] == binding.implementation_digest
    assert definition["input_schema_checksum"] == binding.input_schema_checksum
    assert definition["output_schema_checksum"] == binding.output_schema_checksum
    assert definition["workflow_type"] is None and definition["dependencies"] == []
    actual = await context.client.get(f"/api/v1/connectors/{parent['id']}/versions/1")
    assert actual.status_code == 200 and actual.json() == response.json()
