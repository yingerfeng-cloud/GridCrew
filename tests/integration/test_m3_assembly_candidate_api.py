"""Candidate API persists real versions and isolation; no model/evaluation success is claimed."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import AsyncIterator
from dataclasses import replace
from typing import Any
from uuid import UUID, uuid4

import pytest
from gridcrew_api.registry_catalog import server_deployment_catalog
from gridcrew_application import (
    AuthorizationRequest,
    ExecutionFactService,
    ResourceConflict,
    ResourceScope,
    mutation_metadata,
)
from gridcrew_application.assembly_candidates import prepare_candidate
from gridcrew_application.authorization import AuthenticationMethod
from gridcrew_application.employee_assembly import AssemblyDraftService
from gridcrew_application.policy import Action
from gridcrew_application.workforce import _template_document
from gridcrew_contracts.employee_assembly import AssemblyCandidateView
from gridcrew_contracts.platform_skills import (
    FileInspectionInput,
    FileInspectionOutput,
    FileVerificationOutput,
)
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum
from gridcrew_domain.release_use import ReleasePurpose, ReleaseUseDenied, require_release_use
from gridcrew_persistence.employee_assembly import SqlAssemblyDraftStore
from gridcrew_persistence.execution import SqlExecutionFactStore
from gridcrew_persistence.models import Task
from gridcrew_tool_gateway.platform_tools import (
    FILE_SKILL_BINDING,
    FILE_TOOL_BINDING,
    platform_bindings,
)
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tests.integration.test_m3_assembly_draft_api import create
from tests.integration.test_m3_assembly_draft_api import drafts as drafts
from tests.integration.test_m3_platform_handlers import register
from tests.integration.test_m3_registry_api import (
    Context,
    actor,
    dependency_from_view,
    workflow_payload,
)
from tests.integration.test_m3_registry_api import context as context
from tests.integration.test_m3_registry_migrations import owned_runtime_url
from tests.integration.test_m3_runtime_policy_api import FAMILIES, definition
from tests.integration.test_m3_runtime_policy_api import policy_context as policy_context

pytestmark = pytest.mark.integration


@pytest.fixture
async def complete(
    drafts: Context,
) -> AsyncIterator[tuple[Context, dict[str, Any], dict[str, Any]]]:
    ctx = drafts
    async with ctx.engine.begin() as connection:
        # Append a genuine template version; never repair the older M2 structural fixture in place.
        responsibilities, sha = _template_document(
            "Candidate construction", ["Verify synthetic files"], 1
        )
        await connection.execute(
            text(
                "INSERT INTO position_template_versions (tenant_id, template_id, version, name, "
                "responsibilities, schema_version, checksum, created_by) VALUES "
                "(:tenant, :template, 2, 'Candidate construction', "
                "CAST(:body AS jsonb), 1, :sha, :owner)"
            ),
            {**ctx.ids, "body": json.dumps({"items": responsibilities}), "sha": sha},
        )
        await connection.execute(
            text(
                "UPDATE positions SET template_version = 2, "
                "version = version + 1 WHERE id = :position"
            ),
            ctx.ids,
        )
        await actor(
            connection, ctx.ids, (Action.POSITION_TEMPLATE_READ.value,), principal=ctx.ids["owner"]
        )
    initial = await create(ctx)
    content = initial["snapshot"]["content"]
    workflow = await ctx.create("workflow-definitions")
    response = await ctx.client.post(
        f"/api/v1/workflow-definitions/{workflow['id']}/versions",
        json=workflow_payload(),
        headers={"If-Match": "1", "Idempotency-Key": uuid4().hex},
    )
    assert response.status_code == 201, response.text
    content["workflow"] = dependency_from_view(response.json())
    bindings = {b.binding_id: b for b in platform_bindings()}
    tool = await register(
        ctx, bindings[FILE_TOOL_BINDING], FileInspectionInput, FileInspectionOutput, []
    )
    skill = await register(
        ctx, bindings[FILE_SKILL_BINDING], FileInspectionInput, FileVerificationOutput, [tool]
    )
    content.update(
        {
            "skills": [skill],
            "responsibilities": ["Verify synthetic files"],
            "prohibited_goals": ["Never access business data"],
        }
    )
    for route, kind in FAMILIES.items():
        parent = await ctx.create(route)
        value = await definition(ctx, kind)
        if kind == "data_scope_policy":
            value["workspace_ids"] = []
            content["permission_policies"] = value["permission_policies"]
        response = await ctx.client.post(
            f"/api/v1/{route}/{parent['id']}/versions",
            json={"expected_current_version": 0, "definition": value, "reason": "Candidate policy"},
            headers={"If-Match": "1", "Idempotency-Key": uuid4().hex},
        )
        assert response.status_code == 201, response.text
        saved = response.json()
        content[kind] = {
            "kind": kind,
            "scope": saved["snapshot"]["scope"],
            "object_id": parent["id"],
            "version": 1,
            "schema_version": 1,
            "checksum": saved["checksum"],
        }
    response = await ctx.client.patch(
        f"/api/v1/employee-assembly-drafts/{initial['snapshot']['draft_id']}",
        json={"content": content, "reason": "Complete candidate draft"},
        headers={"If-Match": "1", "Idempotency-Key": uuid4().hex},
    )
    assert response.status_code == 200, response.text
    yield ctx, response.json(), tool


async def facts(ctx: Context) -> str:
    tables = (
        "principals",
        "service_identities",
        "tenant_memberships",
        "workspaces",
        "workspace_memberships",
        "role_assignments",
        "employee_releases",
        "employee_evaluation_contexts",
        "employee_release_evaluation_bindings",
        "release_dependency_references",
        "release_dependency_edges",
        "employee_release_policy_references",
        "employee_release_publications",
        "employee_workspace_activations",
        "tasks",
        "temporal_dispatch_records",
        "outbox_events",
    )
    values = {}
    async with ctx.engine.connect() as connection:
        for table in tables:
            values[table] = sorted(
                (
                    await connection.execute(
                        text(
                            f'SELECT row_to_json(t)::text FROM "{table}" t'  # noqa: S608 -- fixed test list
                        )
                    )
                ).scalars()
            )
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


async def post(
    ctx: Context, draft: dict[str, Any], key: str | None = None, revision: int = 2
) -> Any:
    return await ctx.client.post(
        f"/api/v1/employee-assembly-drafts/{draft['snapshot']['draft_id']}/candidates",
        json={"reason": "Freeze real candidate"},
        headers={"If-Match": str(revision), "Idempotency-Key": key or uuid4().hex},
    )


async def test_runtime_role_freezes_candidate_without_locking_immutable_versions(
    complete: tuple[Context, dict[str, Any], dict[str, Any]],
) -> None:
    ctx, draft, _ = complete
    engine = create_async_engine(owned_runtime_url())
    try:
        async with engine.connect() as connection:
            assert await connection.scalar(text("SELECT current_user")) == "gridcrew"
            for table in (
                "position_template_versions",
                "position_versions",
                "permission_policy_versions",
                "skill_versions",
                "tool_versions",
                "model_policy_versions",
            ):
                assert not await connection.scalar(
                    text("SELECT has_table_privilege(current_user, :table, 'UPDATE')"),
                    {"table": table},
                )
        runtime = ctx.app.state.runtime
        runtime.assembly_drafts = AssemblyDraftService(
            runtime.authorization,
            SqlAssemblyDraftStore.from_engine(engine),
            runtime.registry,
            runtime.runtime_policies,
            server_deployment_catalog(),
        )
        response = await post(ctx, draft)
        assert response.status_code == 201, response.text
        result = AssemblyCandidateView.model_validate(response.json())
        assert result.snapshot.draft_checksum == draft["checksum"]
        assert result.evaluation_state == "not_started"
        assert result.publication_state == "not_published"
    finally:
        await engine.dispose()


@pytest.mark.parametrize(
    "manifest,qualified",
    [
        ({}, False),
        ({"schema_version": 1, "purpose": "evaluation"}, False),
        ({"schema_version": "2", "purpose": "evaluation"}, False),
        ({"schema_version": 2, "purpose": "calibration"}, False),
        ({"schema_version": 2, "purpose": "evaluation"}, True),
        ({"schema_version": 2, "purpose": "formal"}, True),
    ],
)
async def test_assembled_task_labels_never_replace_the_actual_qualified_source(
    complete: tuple[Context, dict[str, Any], dict[str, Any]],
    manifest: dict[str, object],
    qualified: bool,
) -> None:
    """Real application-role INSERT/commit rejection; no complete Run is claimed here."""
    ctx, draft, _ = complete
    response = await post(ctx, draft)
    assert response.status_code == 201, response.text
    candidate = response.json()
    task_id = uuid4()
    engine = create_async_engine(owned_runtime_url())
    try:
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        async with sessions() as session:
            session.add(
                Task(
                    id=task_id,
                    tenant_id=ctx.ids["tenant"],
                    organization_id=ctx.ids["organization"],
                    workspace_id=UUID(candidate["evaluation_workspace_id"]),
                    requester_principal_id=ctx.ids["owner"],
                    owner_principal_id=ctx.ids["owner"],
                    employee_release_id=UUID(candidate["release_id"]),
                    business_key="unqualified-" + task_id.hex,
                    goal="Never execute this missing-source counterexample",
                    risk_level="low",
                    input_manifest=manifest,
                    input_digest=payload_checksum(manifest),
                )
            )
            if qualified:
                # The typed purpose can be staged while its children are added.
                # Commit still requires the actual case/full Run or formal binding.
                await session.flush()
                assert await session.get(Task, task_id) is not None
                with pytest.raises(DBAPIError, match="requires its original"):
                    await session.commit()
            else:
                with pytest.raises(DBAPIError, match="assembled task requires"):
                    await session.flush()
            await session.rollback()
        async with engine.connect() as connection:
            assert (
                await connection.scalar(
                    text("SELECT count(*) FROM tasks WHERE id=:id"), {"id": task_id}
                )
                == 0
            )
    finally:
        await engine.dispose()


async def test_account_metadata_uses_real_candidate_scope_and_existing_runtime_evidence_constraints(
    complete: tuple[Context, dict[str, Any], dict[str, Any]],
) -> None:
    """Native candidate query/metadata writes; calibration, IAM and blob ports are synthetic."""
    from dataclasses import replace
    from datetime import UTC, datetime, timedelta

    from gridcrew_contracts.assembly import AssetScopeContract
    from gridcrew_contracts.model_targets import ModelAccountAccessDocument
    from gridcrew_persistence.assembly_models import EmployeeEvaluationContext
    from gridcrew_persistence.model_targets import SqlModelTargetProof
    from gridcrew_persistence.models import Evidence
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from tests.test_m3_calibration_account_access import AccountSession
    from tests.test_m3_calibration_account_access import fixture as calibration_fixture

    ctx, draft, _ = complete
    response = await post(ctx, draft)
    assert response.status_code == 201, response.text
    candidate = response.json()
    target_workspace = UUID(candidate["evaluation_workspace_id"])
    scope = AssetScopeContract(
        tenant_id=ctx.ids["tenant"],
        organization_id=ctx.ids["organization"],
        workspace_id=ctx.ids["workspace"],
    )
    _, original, _, store, writer, request, authority = await calibration_fixture(
        native_scope=scope, collector_id=UUID(candidate["evaluation_principal_id"])
    )
    authority.require.return_value.collector = replace(
        authority.require.return_value.collector,
        workspace_scope=frozenset({ctx.ids["workspace"], target_workspace}),
    )
    engine = create_async_engine(owned_runtime_url())
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as sql, sql.begin():

            class NativeMetadataSession(AccountSession):
                def add(self, row: Any) -> None:
                    super().add(row)
                    if isinstance(row, Evidence) and row.source_kind == "model_account_access_v1":
                        sql.add(row)

                async def flush(self) -> None:
                    await sql.flush()

                async def scalars(self, query: Any) -> Any:
                    if query.column_descriptions[0]["entity"] is EmployeeEvaluationContext:
                        return await sql.scalars(query)
                    return await super().scalars(query)

            adapter = NativeMetadataSession()
            adapter.rows, adapter.reservation = original.rows, original.reservation
            # SqlCalibrationStore exposes its session factory under this public attribute.
            store.sessions = lambda: adapter
            assert await sql.scalar(text("SELECT current_user")) == "gridcrew"
            identity = await writer.capture(request, evaluation_workspaces=True)
            assert await writer.capture(request, evaluation_workspaces=True) == identity
        async with async_sessionmaker(engine)() as sql:
            proof, _ = await SqlModelTargetProof.account_document(
                sql,
                scope.model_copy(update={"workspace_id": target_workspace}),
                request.task.target,
                "model_account_access_v1",
                ModelAccountAccessDocument,
                deadline=datetime.now(UTC) + timedelta(minutes=5),
            )
            assert proof.id != identity and proof.workspace_id == target_workspace
            assert proof.organization_id == ctx.ids["organization"]
            shape = await sql.scalar(
                text(
                    "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                    "WHERE conrelid='evidence'::regclass AND conname='ck_evidence_scope'"
                )
            )
            assert "workspace_id IS NULL" in shape and "organization_id IS NULL" in shape
    finally:
        await engine.dispose()


async def test_complete_candidate_freezes_graph_and_creates_separate_denied_identity(
    complete: tuple[Context, dict[str, Any], dict[str, Any]],
) -> None:
    ctx, draft, tool = complete
    async with ctx.engine.connect() as connection:
        old = (
            await connection.execute(
                text(
                    "SELECT snapshot::text, checksum FROM employee_releases "
                    "WHERE tenant_id = :tenant"
                ),
                ctx.ids,
            )
        ).all()
    response = await post(ctx, draft)
    assert response.status_code == 201, response.text
    result = AssemblyCandidateView.model_validate(response.json())
    assert result.snapshot.release_version == 2 and result.snapshot.draft_revision == 2
    assert result.snapshot.draft_checksum == draft["checksum"]
    assert result.snapshot.content.tools == ()  # Tool is a real transitive Skill dependency.
    nodes = result.snapshot.dependency_manifest.nodes
    assert len(nodes) == 11 and any(
        str(n.descriptor.reference.object_id) == tool["reference"]["object_id"] for n in nodes
    )
    assert payload_checksum(result.snapshot.model_dump(mode="json")) == result.checksum
    assert result.evaluation_principal_id != ctx.ids["employee_principal"]
    assert result.evaluation_workspace_id not in ctx.scopes
    async with ctx.engine.connect() as connection:
        values = {
            **ctx.ids,
            "principal": result.evaluation_principal_id,
            "workspace": result.evaluation_workspace_id,
        }
        assert (
            await connection.execute(
                text("SELECT count(*) FROM role_assignments WHERE principal_id = :principal"),
                values,
            )
        ).scalar_one() == 0
        assert (
            await connection.execute(
                text(
                    "SELECT workspace_id FROM workspace_memberships WHERE principal_id = :principal"
                ),
                values,
            )
        ).scalars().all() == [result.evaluation_workspace_id]
        assert (
            await connection.execute(
                text(
                    "SELECT count(*) FROM employee_release_publications WHERE tenant_id = :tenant"
                ),
                values,
            )
        ).scalar_one() == 0
        preserved = (
            await connection.execute(
                text(
                    "SELECT snapshot::text, checksum FROM employee_releases "
                    "WHERE tenant_id = :tenant AND source_kind = 'acceptance_import'"
                ),
                values,
            )
        ).all()
        assert preserved == old
        with pytest.raises(DBAPIError):
            async with connection.begin_nested():
                await connection.execute(
                    text("UPDATE employee_releases SET checksum = :sha WHERE id = :release"),
                    {"sha": "f" * 64, "release": result.release_id},
                )
    store = SqlExecutionFactStore.from_engine(ctx.engine)
    qualification = await store.get_release_qualification(
        ctx.ids["tenant"], result.release_id, workspace_id=result.evaluation_workspace_id
    )
    assert qualification is not None
    auth_context, decision = await ctx.app.state.runtime.authorization.authorize(
        principal_id=result.evaluation_principal_id,
        actor_type=ActorType.SERVICE,
        authentication_method=AuthenticationMethod.TRUSTED_SYSTEM,
        tenant_id=ctx.ids["tenant"],
        request=AuthorizationRequest(
            Action.ARTIFACT_READ.value,
            "artifact",
            ctx.ids["employee"],
            ResourceScope(ctx.ids["tenant"], ctx.ids["organization"], ctx.scopes[2]),
        ),
        source_fingerprint="candidate-isolation-test",
        correlation_id="candidate-isolation-test",
        trace_id="e" * 32,
    )
    assert auth_context is not None and not decision.allowed
    with pytest.raises(ReleaseUseDenied):
        require_release_use(
            qualification.facts,
            purpose=ReleasePurpose.FORMAL,
            scope=qualification.facts.scope,
            environment="development",
            employee_id=ctx.ids["employee"],
            actor_principal_id=ctx.ids["employee_principal"],
            evaluation_context_id=None,
        )


async def test_concurrent_requests_share_receipt_and_serialize_release_numbers(
    complete: tuple[Context, dict[str, Any], dict[str, Any]],
) -> None:
    ctx, draft, _ = complete
    key = uuid4().hex
    responses = await asyncio.gather(post(ctx, draft, key), post(ctx, draft, key))
    assert all(r.status_code == 201 for r in responses), [r.text for r in responses]
    assert responses[0].json() == responses[1].json()
    before = await facts(ctx)
    replay = await post(ctx, draft, key)
    assert replay.status_code == 201 and await facts(ctx) == before
    others = await asyncio.gather(post(ctx, draft), post(ctx, draft))
    assert all(r.status_code == 201 for r in others), [r.text for r in others]
    assert sorted(r.json()["snapshot"]["release_version"] for r in others) == [3, 4]


async def test_stale_revision_and_transitive_permission_or_availability_denial_have_no_facts(
    complete: tuple[Context, dict[str, Any], dict[str, Any]],
) -> None:
    ctx, draft, tool = complete
    before = await facts(ctx)
    assert (await post(ctx, draft, revision=1)).status_code == 409 and await facts(ctx) == before
    ctx.selected = ctx.actors["draft_outside"]
    assert (await post(ctx, draft)).status_code == 403 and await facts(ctx) == before
    ctx.selected = ctx.actors["draft_admin"]
    async with ctx.engine.begin() as connection:
        await connection.execute(
            text("UPDATE tools SET status = 'disabled', revision = revision + 1 WHERE id = :id"),
            {"id": UUID(tool["reference"]["object_id"])},
        )
    before = await facts(ctx)
    denied = await post(ctx, draft)
    assert denied.status_code == 422, denied.text
    assert await facts(ctx) == before


async def test_historical_replay_rechecks_current_permissions_after_draft_advances(
    complete: tuple[Context, dict[str, Any], dict[str, Any]],
) -> None:
    ctx, draft, _ = complete
    key = uuid4().hex
    first = await post(ctx, draft, key)
    assert first.status_code == 201, first.text
    path = f"/api/v1/employee-assembly-drafts/{draft['snapshot']['draft_id']}"
    update = await ctx.client.patch(
        path,
        json={
            "content": {
                **draft["snapshot"]["content"],
                "responsibilities": ["Revised responsibilities"],
            },
            "reason": "New draft",
        },
        headers={"If-Match": "2", "Idempotency-Key": uuid4().hex},
    )
    assert update.status_code == 200, update.text
    before = await facts(ctx)
    replay = await post(ctx, draft, key)
    assert (
        replay.status_code == 201 and replay.json() == first.json() and await facts(ctx) == before
    )
    async with ctx.engine.begin() as connection:
        # Root Skill and its transitive Tool reads share this explicit Registry grant.
        await connection.execute(
            text(
                "UPDATE role_assignments SET status = 'disabled', "
                "version = version + 1 WHERE id = :id"
            ),
            {"id": ctx.assignments["admin"]},
        )
    before = await facts(ctx)
    assert (await post(ctx, draft, key)).status_code == 403 and await facts(ctx) == before


async def enable_history_reads(ctx: Context) -> None:
    async with ctx.engine.begin() as connection:
        await actor(
            connection,
            ctx.ids,
            (Action.EMPLOYEE_RELEASE_READ.value,),
            principal=ctx.ids["owner"],
        )
    runtime = ctx.app.state.runtime
    runtime.execution = ExecutionFactService(
        runtime.authorization,
        SqlExecutionFactStore.from_engine(ctx.engine),
        environment="test",
        assembly_reader=runtime.assembly_drafts,
    )


async def test_candidate_history_keeps_original_revision_and_serializes_same_public_release(
    complete: tuple[Context, dict[str, Any], dict[str, Any]],
) -> None:
    """Native SQL-ASGI coverage, intentionally pending while Docker verification is deferred."""
    ctx, draft, _ = complete
    await enable_history_reads(ctx)
    built = await post(ctx, draft)
    assert built.status_code == 201, built.text
    original = built.json()
    update = await ctx.client.patch(
        f"/api/v1/employee-assembly-drafts/{draft['snapshot']['draft_id']}",
        json={
            "content": {**draft["snapshot"]["content"], "responsibilities": ["New duties"]},
            "reason": "Advance without rewriting historical candidate",
        },
        headers={"If-Match": "2", "Idempotency-Key": uuid4().hex},
    )
    assert update.status_code == 200, update.text
    before = await facts(ctx)
    detail = await ctx.client.get(
        f"/api/v1/employee-releases/{original['release_id']}/assembly-snapshot"
    )
    assert detail.status_code == 200, detail.text
    history = detail.json()
    assert history["receipt"] == original
    assert history["status"] == "executable" and history["publication_id"] is None
    assert history["evaluation_service"] == "not_ready"
    page = await ctx.client.get(
        f"/api/v1/digital-employees/{ctx.ids['employee']}/assembly-candidates"
    )
    assert page.status_code == 200 and page.json()["items"] == [history]
    public = await ctx.client.get(f"/api/v1/employee-releases/{original['release_id']}")
    assert public.status_code == 200 and public.json()["source_kind"] == "assembly", public.text
    assert public.json()["checksum"] == original["checksum"]
    assert await facts(ctx) == before


async def test_history_and_public_release_crop_transitive_reads_after_role_withdrawal(
    complete: tuple[Context, dict[str, Any], dict[str, Any]],
) -> None:
    ctx, draft, _ = complete
    await enable_history_reads(ctx)
    built = await post(ctx, draft)
    assert built.status_code == 201, built.text
    release = built.json()["release_id"]
    async with ctx.engine.begin() as connection:
        await connection.execute(
            text(
                "UPDATE role_assignments SET status = 'disabled', version = version + 1 "
                "WHERE id = :id"
            ),
            {"id": ctx.assignments["admin"]},
        )
    before = await facts(ctx)
    page = await ctx.client.get(
        f"/api/v1/digital-employees/{ctx.ids['employee']}/assembly-candidates"
    )
    assert page.status_code == 200, page.text
    assert page.json()["items"] == [] and page.json()["total"] == 0
    for path in (
        f"/api/v1/employee-releases/{release}/assembly-snapshot",
        f"/api/v1/employee-releases/{release}",
    ):
        assert (await ctx.client.get(path)).status_code == 403
    public = await ctx.client.get("/api/v1/employee-releases")
    assert public.status_code == 200, public.text
    assert all(row["id"] != release for row in public.json()["items"])
    assert await facts(ctx) == before


async def test_candidate_scope_does_not_follow_the_employees_new_organization(
    complete: tuple[Context, dict[str, Any], dict[str, Any]],
) -> None:
    ctx, draft, _ = complete
    await enable_history_reads(ctx)
    built = await post(ctx, draft)
    assert built.status_code == 201, built.text
    release = UUID(built.json()["release_id"])
    async with ctx.engine.begin() as connection:
        new_owner, _ = await actor(
            connection,
            ctx.ids,
            (
                Action.EMPLOYEE_ASSEMBLY_READ.value,
                Action.EMPLOYEE_RELEASE_READ.value,
                Action.POSITION_READ.value,
            ),
            scope="organization",
            org=ctx.scopes[1],
        )
        await connection.execute(
            text(
                "UPDATE positions SET organization_id = :org, version = version + 1 "
                "WHERE tenant_id = :tenant AND id = :position"
            ),
            {**ctx.ids, "org": ctx.scopes[1]},
        )
        await connection.execute(
            text(
                "UPDATE digital_employees SET owner_principal_id = :owner, version = version + 1 "
                "WHERE tenant_id = :tenant AND id = :employee"
            ),
            {**ctx.ids, "owner": new_owner.principal_id},
        )
    stored = await SqlExecutionFactStore.from_engine(ctx.engine).get_employee_release(
        ctx.ids["tenant"], release
    )
    assert stored is not None and stored.organization_id == ctx.ids["organization"]
    ctx.selected = new_owner
    before = await facts(ctx)
    page = await ctx.client.get(
        f"/api/v1/digital-employees/{ctx.ids['employee']}/assembly-candidates"
    )
    assert page.status_code == 200 and page.json()["items"] == [], page.text
    for path in (
        f"/api/v1/employee-releases/{release}/assembly-snapshot",
        f"/api/v1/employee-releases/{release}",
    ):
        assert (await ctx.client.get(path)).status_code == 403
    assert await facts(ctx) == before


async def test_rejected_release_insert_rolls_back_sandbox_identity_and_every_business_fact(
    complete: tuple[Context, dict[str, Any], dict[str, Any]],
) -> None:
    ctx, draft, _ = complete
    service = ctx.app.state.runtime.assembly_drafts
    source = await service._employee(
        ctx.selected, ctx.ids["employee"], Action.EMPLOYEE_ASSEMBLY_MANAGE
    )
    record = await service._store.get_draft(ctx.ids["tenant"], UUID(draft["snapshot"]["draft_id"]))
    assert record is not None
    prepared = await prepare_candidate(service, ctx.selected, record, source.scope)
    context, decision = await service._require(
        ctx.selected,
        Action.EMPLOYEE_ASSEMBLY_MANAGE,
        record.snapshot.draft_id,
        source.scope,
        source.identity.owner_principal_id,
        source.employee_status,
    )
    metadata = mutation_metadata(
        context,
        decision,
        Action.EMPLOYEE_ASSEMBLY_MANAGE,
        uuid4().hex,
        {"operation": "controlled-rollback-test"},
        reason="Invalid Workflow build must roll back",
    )
    invalid = replace(
        prepared, workflow=prepared.workflow.model_copy(update={"build_id": "not-deployed"})
    )
    before = await facts(ctx)
    with pytest.raises(ResourceConflict):
        await service._store.create_candidate(
            context=context, source=source, prepared=invalid, metadata=metadata
        )
    assert await facts(ctx) == before
