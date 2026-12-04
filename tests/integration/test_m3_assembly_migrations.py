"Native PostgreSQL assembly invariants; fixture bindings do not prove deployed Skills."

from __future__ import annotations

import asyncio
import copy
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from asyncpg import PostgresError  # type: ignore[import-untyped]
from gridcrew_application import ActorContext, AuthenticationMethod, MutationMetadata
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot, AssemblyDraftSnapshot
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.change_log import append_change
from gridcrew_persistence.models import EmployeeRelease
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession, create_async_engine

from tests.integration.test_m2_task_delivery import _seed_task_source
from tests.integration.test_m3_registry_migrations import (
    M3_HEAD,
    ROOT,
    migrate,
    owned_url,
    seed_object,
)

pytestmark = pytest.mark.integration


@pytest.fixture
async def database() -> AsyncIterator[tuple[AsyncEngine, dict[str, UUID]]]:
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    ids, _ = await _seed_task_source(engine)
    try:
        yield engine, ids
    finally:
        await engine.dispose()


def reference(
    kind: str, object_id: UUID, checksum: str, ids: dict[str, UUID], *, org: bool = False
) -> dict[str, Any]:
    return {
        "kind": kind,
        "object_id": str(object_id),
        "version": 1,
        "checksum": checksum,
        "schema_version": 1,
        "scope": {
            "tenant_id": str(ids["tenant"]),
            "organization_id": str(ids["organization"]) if org else None,
            "workspace_id": None,
        },
    }


def descriptor(ref: dict[str, Any]) -> dict[str, Any]:
    return {
        "reference": ref,
        "binding_id": None,
        "implementation_digest": None,
        "input_schema_checksum": None,
        "output_schema_checksum": None,
    }


async def candidate_body(connection: AsyncConnection, ids: dict[str, UUID]) -> dict[str, Any]:
    position_sha = (
        await connection.execute(
            text(
                "SELECT checksum FROM position_versions WHERE tenant_id = :tenant "
                "AND object_id = :position AND version = 1"
            ),
            ids,
        )
    ).scalar_one()
    scope = {
        "tenant_id": str(ids["tenant"]),
        "organization_id": str(ids["organization"]),
        "workspace_id": None,
    }
    content: dict[str, Any] = {
        "schema_version": 1,
        "position": reference("position", ids["position"], position_sha, ids, org=True),
        "responsibilities": ["核验合成文件"],
        "prohibited_goals": ["禁止写入正式数据"],
        "escalation_rules": [],
        "tools": [],
        "connectors": [],
        "environments": [],
        "knowledge": [],
        "permission_policies": [reference("permission_policy", ids["policy"], "c" * 64, ids)],
    }
    # Original M2 fixture stores a fixed permission checksum; obtain its actual value.
    permission_sha = (
        await connection.execute(
            text(
                "SELECT checksum FROM permission_policy_versions WHERE tenant_id "
                "= :tenant AND policy_id = :policy AND version = 1"
            ),
            ids,
        )
    ).scalar_one()
    content["permission_policies"] = [
        reference("permission_policy", ids["policy"], permission_sha, ids)
    ]
    nodes: list[dict[str, Any]] = [
        {"descriptor": descriptor(content["position"]), "dependencies": []},
        {"descriptor": descriptor(content["permission_policies"][0]), "dependencies": []},
    ]
    template_sha = (
        await connection.execute(
            text(
                "SELECT checksum FROM position_template_versions WHERE tenant_id "
                "= :tenant AND template_id = :template AND version = 1"
            ),
            ids,
        )
    ).scalar_one()
    template = descriptor(reference("position_template", ids["template"], template_sha, ids))
    nodes[0]["dependencies"] = [template]
    nodes.append({"descriptor": template, "dependencies": []})
    for kind, stable, versions in (
        ("model_policy", "model_policies", "model_policy_versions"),
        ("autonomy_policy", "autonomy_policies", "autonomy_policy_versions"),
        ("memory_policy", "memory_policies", "memory_policy_versions"),
        ("data_scope_policy", "data_scope_policies", "data_scope_policy_versions"),
        ("prompt", "prompt_templates", "prompt_template_versions"),
        ("workflow", "workflow_definitions", "workflow_definition_versions"),
        ("skill", "skills", "skill_versions"),
    ):
        object_id = await seed_object(connection, stable, ids)
        schemas = {"type": "object"}
        definition = {
            "input_schema": schemas,
            "output_schema": schemas,
            "binding_id": "sql.fixture.v1",
            "implementation_digest": "a" * 64,
            "input_schema_checksum": payload_checksum(schemas),
            "output_schema_checksum": payload_checksum(schemas),
            "dependencies": [],
            "workflow_type": "SqlStructuralFixtureWorkflow",
            "workflow_build_id": "sql-structural-fixture-v1",
            "workflow_contract_version": 1,
        }
        body = {
            "kind": kind,
            "scope": {
                "tenant_id": str(ids["tenant"]),
                "organization_id": None,
                "workspace_id": None,
            },
            "object_id": str(object_id),
            "version": 1,
            "definition": definition,
        }
        sha = payload_checksum(body)
        await connection.execute(
            text(
                f"INSERT INTO {versions} "  # noqa: S608 -- fixed tuple identifiers
                "(tenant_id, object_id, version, snapshot, checksum, created_by) "
                "VALUES (:tenant, :object, 1, CAST(:body AS jsonb), :sha, :owner)"
            ),
            {**ids, "object": object_id, "body": json.dumps(body), "sha": sha},
        )
        ref = reference(kind, object_id, sha, ids)
        dep = descriptor(ref)
        if kind in {"workflow", "skill"}:
            dep.update(
                {
                    key: definition[key]
                    for key in (
                        "binding_id",
                        "implementation_digest",
                        "input_schema_checksum",
                        "output_schema_checksum",
                    )
                }
            )
        nodes.append({"descriptor": dep, "dependencies": []})
        content[kind if kind != "skill" else "skills"] = (
            dep if kind == "workflow" else [dep] if kind == "skill" else ref
        )
    ids["draft"] = uuid4()
    draft = {
        "schema_version": 1,
        "scope": scope,
        "draft_id": str(ids["draft"]),
        "revision": 1,
        "employee": {
            "employee_id": str(ids["employee"]),
            "principal_id": str(ids["employee_principal"]),
            "business_key": "file-verifier",
            "display_name": "M2 employee",
            "owner_principal_id": str(ids["owner"]),
        },
        "content": content,
    }
    AssemblyDraftSnapshot.model_validate(draft)
    await connection.execute(
        text(
            "INSERT INTO employee_assembly_drafts (id, tenant_id, "
            "employee_id, organization_id, owner_principal_id, created_by, "
            "updated_by) VALUES (:draft, :tenant, :employee, :organization, "
            ":owner, :owner, :owner)"
        ),
        ids,
    )
    await connection.execute(
        text(
            "INSERT INTO employee_assembly_draft_revisions (tenant_id, "
            "draft_id, employee_id, revision, position_id, position_version, "
            "snapshot, checksum, created_by) VALUES (:tenant, :draft, "
            ":employee, 1, :position, 1, CAST(:body AS jsonb), :sha, :owner)"
        ),
        {**ids, "body": json.dumps(draft), "sha": payload_checksum(draft)},
    )
    await connection.execute(
        text(
            "UPDATE employee_assembly_drafts SET current_revision = 1 WHERE "
            "tenant_id = :tenant AND id = :draft"
        ),
        ids,
    )
    manifest = {"schema_version": 2, "scope": scope, "nodes": nodes}
    body = {
        "schema_version": 2,
        "source_kind": "assembly",
        "scope": scope,
        "employee_id": str(ids["employee"]),
        "release_version": 2,
        "draft_id": str(ids["draft"]),
        "draft_revision": 1,
        "draft_checksum": payload_checksum(draft),
        "employee": draft["employee"],
        "content": content,
        "workflow": {
            "type": "SqlStructuralFixtureWorkflow",
            "build_id": "sql-structural-fixture-v1",
            "contract_version": 1,
        },
        "input_schema": {"type": "object"},
        "output_schema": {"type": "object"},
        "policy_references": [f"{ids['policy']}:1"],
        "dependency_manifest": manifest,
        "dependency_checksum": payload_checksum(manifest),
    }
    AssembledReleaseSnapshot.model_validate(body)
    return body


async def insert_candidate(
    connection: AsyncConnection,
    ids: dict[str, UUID],
    body: dict[str, Any],
    *,
    omit_reference: bool = False,
    omit_edge: bool = False,
    orm: bool = False,
) -> UUID:
    release = uuid4()
    if orm:
        async with AsyncSession(
            bind=connection, join_transaction_mode="create_savepoint"
        ) as session:
            session.add(
                EmployeeRelease(
                    id=release,
                    tenant_id=ids["tenant"],
                    digital_employee_id=ids["employee"],
                    release_version=2,
                    workflow_type=body["workflow"]["type"],
                    workflow_build_id=body["workflow"]["build_id"],
                    workflow_contract_version=1,
                    input_schema=body["input_schema"],
                    output_schema=body["output_schema"],
                    dependency_manifest=body["dependency_manifest"],
                    snapshot=body,
                    checksum=payload_checksum(body),
                    source_kind="assembly",
                    status="executable",
                    imported_by=None,
                    imported_at=None,
                    assembled_by=ids["owner"],
                    assembled_at=datetime.now(UTC),
                    draft_id=ids["draft"],
                    draft_revision=1,
                    dependency_checksum=body["dependency_checksum"],
                )
            )
            await session.commit()
    else:
        await _insert_candidate_row(connection, ids, body, release)
    await _insert_candidate_references(
        connection, ids, body, release, omit_reference=omit_reference, omit_edge=omit_edge
    )
    return release


async def _insert_candidate_row(
    connection: AsyncConnection, ids: dict[str, UUID], body: dict[str, Any], release: UUID
) -> None:
    await connection.execute(
        text(
            "INSERT INTO employee_releases (id, tenant_id, "
            "digital_employee_id, release_version, workflow_type, "
            "workflow_build_id, workflow_contract_version, input_schema, "
            "output_schema, dependency_manifest, snapshot, checksum, "
            "source_kind, status, imported_by, imported_at, assembled_by, "
            "assembled_at, draft_id, draft_revision, dependency_checksum) "
            "VALUES (:new, :tenant, :employee, 2, :workflow_type, "
            ":workflow_build, 1, CAST(:schema AS jsonb), CAST(:schema AS "
            "jsonb), CAST(:manifest AS jsonb), CAST(:body AS jsonb), :sha, "
            "'assembly', 'executable', NULL, NULL, :owner, CURRENT_TIMESTAMP, "
            ":draft, 1, :dep_sha)"
        ),
        {
            **ids,
            "new": release,
            "workflow_type": body["workflow"]["type"],
            "workflow_build": body["workflow"]["build_id"],
            "schema": json.dumps(body["input_schema"]),
            "manifest": json.dumps(body["dependency_manifest"]),
            "body": json.dumps(body),
            "sha": payload_checksum(body),
            "dep_sha": body["dependency_checksum"],
        },
    )


async def _insert_candidate_references(
    connection: AsyncConnection,
    ids: dict[str, UUID],
    body: dict[str, Any],
    release: UUID,
    *,
    omit_reference: bool,
    omit_edge: bool,
) -> None:
    nodes = body["dependency_manifest"]["nodes"]
    for node in nodes[1:] if omit_reference else nodes:
        dep = node["descriptor"]
        ref = dep["reference"]
        await connection.execute(
            text(
                "INSERT INTO release_dependency_references (tenant_id, "
                "release_id, kind, object_id, version, checksum, organization_id, "
                "workspace_id, descriptor) VALUES (:tenant, :new, :kind, :object, "
                "1, :sha, :org, NULL, CAST(:dep AS jsonb))"
            ),
            {
                **ids,
                "new": release,
                "kind": ref["kind"],
                "object": UUID(ref["object_id"]),
                "sha": ref["checksum"],
                "org": UUID(ref["scope"]["organization_id"])
                if ref["scope"]["organization_id"]
                else None,
                "dep": json.dumps(dep),
            },
        )
    if not omit_edge:
        for node in nodes:
            parent = node["descriptor"]["reference"]
            for child_dep in node["dependencies"]:
                child = child_dep["reference"]
                await connection.execute(
                    text(
                        "INSERT INTO release_dependency_edges (tenant_id, release_id, "
                        "parent_kind, parent_id, parent_version, child_kind, child_id, "
                        "child_version) VALUES (:tenant, :new, :pk, :pi, 1, :ck, :ci, 1)"
                    ),
                    {
                        **ids,
                        "new": release,
                        "pk": parent["kind"],
                        "pi": UUID(parent["object_id"]),
                        "ck": child["kind"],
                        "ci": UUID(child["object_id"]),
                    },
                )
    await connection.execute(
        text(
            "INSERT INTO employee_release_policy_references (tenant_id, "
            "employee_release_id, policy_id, policy_version) VALUES (:tenant, "
            ":new, :policy, 1)"
        ),
        {**ids, "new": release},
    )


@pytest.mark.parametrize("orm", [False, True])
async def test_canonical_golden_bytes_and_closed_gate(
    database: tuple[AsyncEngine, dict[str, UUID]],
    orm: bool,
) -> None:
    engine, ids = database
    async with engine.begin() as connection:
        value = {"汉字": "甲\n乙", "array": [True, None, 18], "z": {"a": '\\"'}}
        sql_sha = (
            await connection.execute(
                text(
                    "SELECT "
                    "encode(sha256(convert_to(gridcrew_m3_canonical_json(CAST(:value "
                    "AS jsonb)), 'UTF8')), 'hex')"
                ),
                {"value": json.dumps(value)},
            )
        ).scalar_one()
        assert sql_sha == payload_checksum(value)
        body = await candidate_body(connection, ids)
        release = await insert_candidate(connection, ids, body, orm=orm)
        assert (
            await connection.execute(
                text(
                    "SELECT imported_by IS NULL AND imported_at IS NULL "
                    "FROM employee_releases WHERE id = :new"
                ),
                {"new": release},
            )
        ).scalar_one() is True
    async with engine.begin() as connection:
        _params: dict[str, Any]
        for statement, _params in [
            ("UPDATE employee_releases SET source_kind = 'acceptance_import' WHERE id = :new", {}),
            ("UPDATE employee_releases SET snapshot = '{}' WHERE id = :new", {}),
            ("DELETE FROM release_dependency_references WHERE release_id = :new", {}),
            (
                "INSERT INTO evaluation_gate_decisions (id, tenant_id, "
                "employee_id, release_id, candidate_checksum, "
                "dependency_checksum, decision, created_by) VALUES (:id, :tenant, "
                ":employee, :new, :sha, :dep_sha, 'passed', :owner)",
                {},
            ),
            ("UPDATE digital_employees SET active_release_id = :new WHERE id = :employee", {}),
            (
                "INSERT INTO tasks (id, tenant_id, organization_id, workspace_id, "
                "business_key, requester_principal_id, owner_principal_id, employee_release_id, "
                "goal, risk_level, input_manifest, input_digest) VALUES (:id, :tenant, "
                ":organization, :workspace, 'blocked-assembly', :owner, :owner, :new, "
                "'SQL source-purpose rejection', 'low', '{}'::jsonb, :sha)",
                {},
            ),
            (
                "INSERT INTO employee_evaluation_contexts (id, tenant_id, "
                "employee_id, organization_id, workspace_id, principal_id, "
                "created_by) VALUES (:id, :tenant, :employee, :organization, "
                ":workspace, :employee_principal, :owner)",
                {},
            ),
        ]:
            with pytest.raises(DBAPIError):
                async with connection.begin_nested():
                    await connection.execute(
                        text(statement),
                        {
                            **ids,
                            "new": release,
                            "id": uuid4(),
                            "sha": payload_checksum(body),
                            "dep_sha": body["dependency_checksum"],
                        },
                    )


@pytest.mark.parametrize(
    "damage", ["missing", "sha", "scope", "cycle", "edges", "roots", "workflow", "draft"]
)
async def test_candidate_rejects_incomplete_damaged_or_cyclic_closure(
    database: tuple[AsyncEngine, dict[str, UUID]], damage: str
) -> None:
    engine, ids = database
    async with engine.begin() as connection:
        body = await candidate_body(connection, ids)
    body = copy.deepcopy(body)
    body["dependency_manifest"] = copy.deepcopy(body["dependency_manifest"])
    nodes = body["dependency_manifest"]["nodes"]
    if damage == "sha":
        nodes[0]["descriptor"]["reference"]["checksum"] = "0" * 64
    elif damage == "scope":
        nodes[0]["descriptor"]["reference"]["scope"]["tenant_id"] = str(ids["other_tenant"])
    elif damage in {"cycle", "edges"}:
        nodes[0]["dependencies"] = [nodes[1]["descriptor"]]
        if damage == "cycle":
            nodes[1]["dependencies"] = [nodes[0]["descriptor"]]
    elif damage == "roots":
        nodes.pop()  # Removes the selected Skill from the claimed closure.
    elif damage == "workflow":
        body["workflow"]["build_id"] = "not-deployed"
    elif damage == "draft":
        body["content"]["responsibilities"] = ["changed after draft validation"]
    body["dependency_checksum"] = payload_checksum(body["dependency_manifest"])
    with pytest.raises(DBAPIError):
        async with engine.begin() as connection:
            await insert_candidate(
                connection,
                ids,
                body,
                omit_reference=damage == "missing",
                omit_edge=damage == "edges",
            )
    async with engine.connect() as connection:
        assert (
            await connection.execute(
                text(
                    "SELECT count(*) FROM employee_releases WHERE tenant_id = :tenant "
                    "AND source_kind = 'assembly'"
                ),
                ids,
            )
        ).scalar_one() == 0


async def test_position_history_is_append_only_and_downgrade_refuses_loss(
    database: tuple[AsyncEngine, dict[str, UUID]], monkeypatch: pytest.MonkeyPatch
) -> None:
    engine, ids = database
    async with engine.begin() as connection:
        with pytest.raises(DBAPIError):
            async with connection.begin_nested():
                await connection.execute(
                    text("UPDATE positions SET status = 'disabled' WHERE id = :position"), ids
                )
        await connection.execute(
            text(
                "UPDATE positions SET status = 'disabled', version = version + 1 "
                "WHERE id = :position"
            ),
            ids,
        )
        assert (
            await connection.execute(
                text("SELECT count(*) FROM position_versions WHERE object_id = :position"), ids
            )
        ).scalar_one() == 2
    monkeypatch.setenv("GRIDCREW_DATABASE_URL", owned_url())
    with pytest.raises((DBAPIError, PostgresError), match="cannot discard"):
        await asyncio.to_thread(
            command.downgrade, Config(ROOT / "migrations/alembic.ini"), "0017_m3_registry_versions"
        )


async def test_dependency_manifest_reads_one_snapshot_and_rejects_a_missing_version(
    database: tuple[AsyncEngine, dict[str, UUID]],
) -> None:
    from gridcrew_application import InvalidMutation
    from gridcrew_persistence.execution import _verify_current_dependencies

    engine, ids = database
    async with engine.begin() as connection:
        snapshot = AssembledReleaseSnapshot.model_validate(await candidate_body(connection, ids))
    statements = 0

    def count(*_: object) -> None:
        nonlocal statements
        statements += 1

    event.listen(engine.sync_engine, "before_cursor_execute", count)
    try:
        async with AsyncSession(engine) as session:
            await _verify_current_dependencies(session, snapshot)
            assert statements == 1
            manifest = snapshot.dependency_manifest
            nodes = list(manifest.nodes)
            index = next(
                i for i, node in enumerate(nodes) if node.descriptor.reference.kind == "skill"
            )
            descriptor = nodes[index].descriptor
            missing = descriptor.reference.model_copy(update={"version": 2})
            nodes[index] = nodes[index].model_copy(
                update={"descriptor": descriptor.model_copy(update={"reference": missing})}
            )
            changed = snapshot.model_copy(
                update={"dependency_manifest": manifest.model_copy(update={"nodes": tuple(nodes)})}
            )
            with pytest.raises(InvalidMutation, match="dependency is unavailable"):
                await _verify_current_dependencies(session, changed)
            assert statements == 2
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", count)


async def test_qualification_reads_real_context_and_current_identity(
    database: tuple[AsyncEngine, dict[str, UUID]],
) -> None:
    from gridcrew_domain.assembly import AssetScope
    from gridcrew_domain.release_use import ReleasePurpose, ReleaseUseDenied, require_release_use
    from gridcrew_persistence.execution import SqlExecutionFactStore

    engine, ids = database
    sandbox, principal, context_id = uuid4(), uuid4(), uuid4()
    async with engine.begin() as connection:
        body = await candidate_body(connection, ids)
        release = await insert_candidate(connection, ids, body)
        await connection.execute(
            text(
                "INSERT INTO workspaces (id, tenant_id, organization_id, "
                "business_key, name, created_by, updated_by) VALUES (:sandbox, "
                ":tenant, :organization, :key, 'isolated structural SQL fixture', "
                ":owner, :owner)"
            ),
            {**ids, "sandbox": sandbox, "key": str(sandbox)},
        )
        await connection.execute(
            text(
                "INSERT INTO principals (id, actor_type, status, display_name) "
                "VALUES (:principal, 'service', 'active', 'isolated SQL fixture "
                "principal')"
            ),
            {"principal": principal},
        )
        await connection.execute(
            text(
                "INSERT INTO tenant_memberships (id, tenant_id, principal_id, "
                "status, created_by, updated_by) VALUES (:id, :tenant, "
                ":principal, 'active', :owner, :owner)"
            ),
            {**ids, "id": uuid4(), "principal": principal},
        )
        await connection.execute(
            text(
                "INSERT INTO service_identities (id, tenant_id, principal_id, "
                "business_key, credential_ref, purpose, status, created_by, "
                "updated_by) VALUES (:id, :tenant, :principal, :key, "
                "'env:GRIDCREW_TEST_SANDBOX_CREDENTIAL', 'SQL structural "
                "qualification test only', 'active', :owner, :owner)"
            ),
            {**ids, "id": uuid4(), "principal": principal, "key": str(principal)},
        )
        await connection.execute(
            text(
                "INSERT INTO employee_evaluation_contexts (id, tenant_id, "
                "employee_id, organization_id, workspace_id, principal_id, "
                "created_by) VALUES (:context, :tenant, :employee, :organization, "
                ":sandbox, :principal, :owner)"
            ),
            {**ids, "context": context_id, "sandbox": sandbox, "principal": principal},
        )
        await connection.execute(
            text(
                "INSERT INTO employee_release_evaluation_bindings (tenant_id, "
                "employee_id, release_id, context_id) VALUES (:tenant, :employee, "
                ":release, :context)"
            ),
            {**ids, "release": release, "context": context_id},
        )
    store = SqlExecutionFactStore.from_engine(engine)
    result = await store.get_release_qualification(ids["tenant"], release, workspace_id=sandbox)
    assert result is not None and result.assembled_snapshot is not None
    assert result.facts.evaluation_context_id == context_id and not result.facts.published
    args: dict[str, Any] = {
        "scope": AssetScope(ids["tenant"], ids["organization"], sandbox),
        "employee_id": ids["employee"],
        "actor_principal_id": principal,
        "environment": "test",
        "evaluation_context_id": context_id,
    }
    require_release_use(result.facts, purpose=ReleasePurpose.EVALUATION, **args)
    with pytest.raises(ReleaseUseDenied):
        require_release_use(
            result.facts, purpose=ReleasePurpose.FORMAL, **{**args, "evaluation_context_id": None}
        )
    original = await store.get_release_qualification(
        ids["tenant"], ids["release"], workspace_id=ids["workspace"]
    )
    assert original is not None and original.assembled_snapshot is None
    require_release_use(
        original.facts,
        purpose=ReleasePurpose.ACCEPTANCE,
        **{
            **args,
            "scope": AssetScope(ids["tenant"], ids["organization"], ids["workspace"]),
            "evaluation_context_id": None,
        },
    )
    assert (
        await store.get_release_qualification(ids["other_tenant"], release, workspace_id=sandbox)
        is None
    )
    async with engine.begin() as connection:
        await connection.execute(
            text(
                "UPDATE service_identities SET status = 'disabled' WHERE "
                "tenant_id = :tenant AND principal_id = :principal"
            ),
            {**ids, "principal": principal},
        )
    disabled = await store.get_release_qualification(ids["tenant"], release, workspace_id=sandbox)
    assert disabled is not None and disabled.facts.evaluation_context_id is None
    with pytest.raises(ReleaseUseDenied):
        require_release_use(disabled.facts, purpose=ReleasePurpose.EVALUATION, **args)
    from gridcrew_application import InvalidMutation

    skill_id = UUID(body["content"]["skills"][0]["reference"]["object_id"])
    async with engine.begin() as connection:
        await connection.execute(
            text(
                "UPDATE skills SET status = 'disabled', revision = revision + 1 "
                "WHERE tenant_id = :tenant AND id = :skill"
            ),
            {**ids, "skill": skill_id},
        )
    with pytest.raises(InvalidMutation, match="dependency is unavailable"):
        await store.get_release_qualification(ids["tenant"], release, workspace_id=sandbox)


async def test_revocation_requires_matching_append_only_fact(
    database: tuple[AsyncEngine, dict[str, UUID]],
) -> None:
    from gridcrew_persistence.execution import SqlExecutionFactStore

    engine, ids = database
    async with engine.begin() as connection:
        body = await candidate_body(connection, ids)
        release = await insert_candidate(connection, ids, body)
    params: dict[str, Any] = {**ids, "new": release, "id": uuid4(), "op": uuid4()}
    revoke = text(
        "UPDATE employee_releases SET status = 'revoked', revoked_by = "
        ":owner, revoked_at = CURRENT_TIMESTAMP, revoke_reason = 'SQL "
        "invariant verification' WHERE id = :new"
    )
    insert_revocation = text(
        "INSERT INTO employee_release_revocations (id, tenant_id, "
        "employee_id, release_id, revoked_by, reason, operation_id, "
        "request_hash) VALUES (:id, :tenant, :employee, :new, :owner, "
        "'SQL invariant verification', :op, :sha)"
    )
    params["sha"] = "0" * 64
    with pytest.raises(DBAPIError, match=r"revocation.*atomic"):
        async with engine.begin() as connection:
            await connection.execute(revoke, params)
    with pytest.raises(DBAPIError, match=r"revocation.*atomic"):
        async with engine.begin() as connection:
            await connection.execute(revoke, params)
            await connection.execute(insert_revocation, params)
    async with AsyncSession(engine) as session, session.begin():
        await session.execute(revoke, params)
        await session.execute(insert_revocation, params)
        await append_change(
            session,
            context=ActorContext(
                ids["owner"],
                ActorType.HUMAN,
                AuthenticationMethod.BROWSER_SESSION,
                ids["tenant"],
                uuid4(),
                correlation_id="sql-revocation",
                trace_id="sql-revocation",
            ),
            metadata=MutationMetadata(
                action="employee_release:revoke",
                idempotency_key="employee-activation:" + str(params["op"]),
                request_digest="0" * 64,
                policy_versions=(),
                reason="SQL invariant verification",
            ),
            object_type="employee_activation_operation",
            object_id=params["op"],
            object_version=1,
            result={
                "action": "revoke",
                "release_id": str(release),
                "revocation_id": str(params["id"]),
                "employee_id": str(ids["employee"]),
                "tenant_id": str(ids["tenant"]),
                "actor_id": str(ids["owner"]),
                "operation_id": str(params["op"]),
                "request_checksum": "0" * 64,
            },
            before=None,
            organization_id=ids["organization"],
            workspace_id=None,
        )
    result = await SqlExecutionFactStore.from_engine(engine).get_release_qualification(
        ids["tenant"], release, workspace_id=ids["workspace"]
    )
    assert result is not None and result.facts.status == "revoked"
    async with engine.begin() as connection:
        with pytest.raises(DBAPIError, match="immutable"):
            async with connection.begin_nested():
                await connection.execute(
                    text(
                        "UPDATE employee_release_revocations SET reason = 'changed' WHERE id = :id"
                    ),
                    params,
                )
        with pytest.raises(DBAPIError, match="immutable"):
            async with connection.begin_nested():
                await connection.execute(
                    text(
                        "UPDATE employee_releases SET status = 'executable', revoked_by = "
                        "NULL, revoked_at = NULL, revoke_reason = NULL WHERE id = :new"
                    ),
                    params,
                )
