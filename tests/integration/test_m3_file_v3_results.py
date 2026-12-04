"""0088 installed PG predicates, real rejected INSERTs and rollback-only DDL/history.

Positive File Tool/Skill rows come from production publishers with explicit
SQL/native/blob doubles. Predicate ports are not persisted formal Task results.
Actual orphan INSERTs below keep all public triggers enabled and must be rejected.
The delivery history fixture has a real Task FK but no complete deferred delivery
graph; it is always rolled back and is not a completed delivery or M3 case.
"""

import asyncio
import json
from copy import deepcopy
from importlib import import_module
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from gridcrew_contracts.file_inspection_v3 import FILE_SKILL_BINDING_V3, FILE_TOOL_BINDING_V3
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.capability_attempt_models import SkillAttempt, ToolCallAttempt
from gridcrew_persistence.capability_models import SkillRun, ToolCall
from gridcrew_persistence.capability_result_models import SkillRunResult, ToolCallResult
from gridcrew_persistence.file_tool_dispatch_models import FileToolDispatchRecord
from gridcrew_persistence.models import ActivityOperation
from sqlalchemy import Table, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from tests.fixtures.m3_file_v3_results import delivery_fixture_v3, file_result_fixture_v3
from tests.integration.test_m3_file_v2_results import dispatch_rejects, result_rejects, row_payload
from tests.integration.test_m3_registry_api import Context
from tests.integration.test_m3_registry_api import context as context
from tests.integration.test_m3_registry_migrations import M3_HEAD, migrate, owned_url

pytestmark = pytest.mark.integration
MIGRATION = import_module("migrations.versions.0088_m3_file_v3_result_graph")
DELIVERY_HEAD = import_module("migrations.versions.0111_m3_delivery_review")
HELPER = import_module("migrations.versions.0062_m3_estimated_decision_graph")


@pytest.mark.parametrize("nested", [False, True])
async def test_installed_v3_dispatch_and_result_predicates_bind_exact_native_ports(
    monkeypatch: pytest.MonkeyPatch, nested: bool
) -> None:
    fixture = await file_result_fixture_v3(monkeypatch, nested=nested)
    if nested:
        await fixture.f.f.writer.register(fixture.f.f.request)
        await fixture.attempts.admit(fixture.f.f.request)
    await fixture.publisher.capture(await fixture.gateway.execute(fixture.request))
    call = fixture.f
    original = call.f.rows
    dispatch = original[FileToolDispatchRecord][0]
    tool = original[ToolCall][0]
    definition = call.f.f.d.records[tool.capability_id].definition.to_payload()
    assert definition["binding_id"] == FILE_TOOL_BINDING_V3
    rows: dict[str, Any] = {
        "new_row": row_payload(dispatch),
        "tool_calls": [row_payload(tool)],
        "tool_call_attempts": [row_payload(v) for v in original[ToolCallAttempt]],
        "activity_operations": [row_payload(v) for v in original[ActivityOperation]],
        "tool_versions": [
            {
                "tenant_id": str(tool.tenant_id),
                "object_id": str(tool.capability_id),
                "version": tool.capability_version,
                "snapshot": {"definition": definition},
            }
        ],
    }
    result_rows: dict[str, Any] = {
        "new_row": row_payload(original[ToolCallResult][0]),
        "dispatches": [row_payload(dispatch)],
        "definition": definition,
    }
    assert rows["new_row"]["body"]["schema_version"] == 3
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as c:
            bodies = MIGRATION.updated_bodies()
            bodies[MIGRATION.DELIVERY] = DELIVERY_HEAD.updated_body()
            for name, expected in bodies.items():
                assert (
                    await c.scalar(
                        text("SELECT prosrc FROM pg_proc WHERE oid=CAST(:name AS regprocedure)"),
                        {"name": "public." + name + "()"},
                    )
                    == expected
                )
            assert not await dispatch_rejects(c, bodies[MIGRATION.DISPATCH], rows)
            assert not await result_rejects(c, bodies[MIGRATION.RESULT], result_rows)
            assert await dispatch_rejects(c, MIGRATION.original_bodies()[MIGRATION.DISPATCH], rows)
            for field in ("tenant_id", "task_id", "registration_id", "attempt_id", "created_by"):
                changed = deepcopy(rows)
                changed["new_row"][field] = str(uuid4())
                assert await dispatch_rejects(c, bodies[MIGRATION.DISPATCH], changed)
            for schema in (1, 2, "3", None):
                changed = deepcopy(rows)
                changed["new_row"]["body"]["schema_version"] = schema
                assert await dispatch_rejects(c, bodies[MIGRATION.DISPATCH], changed)
            for field, value in (
                ("binding_id", "gridcrew.m3.artifact.inspect.tool.v2"),
                ("implementation_digest", "f" * 64),
                ("output_schema_checksum", "f" * 64),
                ("parameter_checksum", "invalid"),
                ("timeout_seconds", 301),
                ("native_attempt", {}),
                ("capability", {}),
            ):
                changed = deepcopy(rows)
                changed["new_row"]["body"][field] = value
                assert await dispatch_rejects(c, bodies[MIGRATION.DISPATCH], changed)
            for field in ("tenant_id", "task_id", "registration_id", "attempt_id"):
                changed = deepcopy(result_rows)
                changed["new_row"][field] = str(uuid4())
                assert await result_rejects(c, bodies[MIGRATION.RESULT], changed)
            for field, value in (
                ("request_checksum", "f" * 64),
                ("parameter_checksum", "f" * 64),
                ("implementation_digest", "f" * 64),
                ("output_schema_checksum", "f" * 64),
                ("actor_principal_id", str(uuid4())),
                ("native_attempt", {}),
                ("capability", {}),
            ):
                changed = deepcopy(result_rows)
                changed["new_row"]["body"][field] = value
                assert await result_rejects(c, bodies[MIGRATION.RESULT], changed)
            for binding in ("gridcrew.m3.artifact.inspect.tool.v2", "invalid"):
                changed = deepcopy(result_rows)
                changed["dispatches"][0]["body"]["binding_id"] = binding
                assert await result_rejects(c, bodies[MIGRATION.RESULT], changed)
            changed = deepcopy(result_rows)
            changed["dispatches"] = []
            assert await result_rejects(c, bodies[MIGRATION.RESULT], changed)
    finally:
        await engine.dispose()


async def test_actual_public_triggers_reject_unpersisted_v3_tool_and_skill_result_graphs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real BEFORE triggers, with absent parents; no successful formal INSERT is claimed."""
    fixture = await delivery_fixture_v3(monkeypatch)
    rows = fixture.f.f.f.rows
    tool = rows[ToolCallResult][0]
    skill = rows[SkillRunResult][0]
    registry = fixture.f.f.f.f.d.records
    assert registry[UUID(tool.body["capability"]["object_id"])].definition.binding.binding_id == (
        FILE_TOOL_BINDING_V3
    )
    assert registry[UUID(skill.body["capability"]["object_id"])].definition.binding.binding_id == (
        FILE_SKILL_BINDING_V3
    )
    assert skill.body["child_result_ids"] == [str(tool.id)]
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as c:
            for model, message in (
                (FileToolDispatchRecord, "file Tool dispatch graph differs"),
                (ToolCallResult, "capability result differs"),
                (SkillRunResult, "capability result differs"),
            ):
                row = row_payload(rows[model][0])
                assert (
                    await c.scalar(
                        text("SELECT count(*) FROM public.tasks WHERE id=:task"),
                        {"task": row["task_id"]},
                    )
                    == 0
                )
                with pytest.raises(DBAPIError, match=message) as rejected:
                    async with c.begin_nested():
                        await c.execute(cast(Table, model.__table__).insert().values(**row))
                assert getattr(rejected.value.orig, "sqlstate", None) == "23514"
                assert (
                    await c.scalar(
                        model.__table__.select()
                        .with_only_columns(model.__table__.c.id)
                        .where(model.__table__.c.id == row["id"])
                    )
                    is None
                )
    finally:
        await engine.dispose()


@pytest.mark.parametrize("skill", [False, True])
async def test_installed_capability_identity_clause_accepts_v3_tool_skill_ports_and_rejects_forgery(
    monkeypatch: pytest.MonkeyPatch, skill: bool
) -> None:
    """The exact installed first identity clause; Artifact/Evidence/child joins are separate."""
    fixture = await delivery_fixture_v3(monkeypatch)
    original = fixture.f.f.f.rows
    result = original[SkillRunResult if skill else ToolCallResult][0]
    root = original[SkillRun if skill else ToolCall][0]
    admitted = original[SkillAttempt if skill else ToolCallAttempt][0]
    definition = fixture.f.f.f.f.d.records[root.capability_id].definition.to_payload()
    assert definition["binding_id"] == (FILE_SKILL_BINDING_V3 if skill else FILE_TOOL_BINDING_V3)
    root_table = "skill_runs" if skill else "tool_calls"
    attempt_table = "skill_attempts" if skill else "tool_call_attempts"
    result_table = "skill_run_results" if skill else "tool_call_results"
    root_capability = (
        "root.snapshot->'step'->'capability'"
        if skill
        else "CASE WHEN root.parent_skill_run_id IS NULL THEN root.snapshot->'step'->'capability' "
        "ELSE root.snapshot->'tool' END"
    )
    native = (
        "root.request_hash" if skill else "COALESCE(root.native_request_hash,root.request_hash)"
    )
    tools = "(root.snapshot->'step'->>'tool_operations')::integer" if skill else "1"
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as c:
            source = await c.scalar(
                text(
                    "SELECT prosrc FROM pg_proc WHERE "
                    "oid='public.gridcrew_capability_result_graph()'::regprocedure"
                )
            )
            start, end = "    IF root.id IS NULL", "       OR NOT EXISTS ("
            assert isinstance(source, str) and source.count(start) == 1
            prefix = "root.id IS NULL" + source.split(start, 1)[1].split(end, 1)[0]
            assert "jsonb_typeof(children)" in prefix and "output_schema_checksum" in prefix
            prefix = (
                prefix.replace("version_body->", "CAST(:definition AS jsonb)->")
                .replace("body->", "NEW.body->")
                .replace("IS DISTINCT FROM kind", "IS DISTINCT FROM CAST(:kind AS text)")
                .replace(
                    "IS DISTINCT FROM capability", "IS DISTINCT FROM (" + root_capability + ")"
                )
                .replace("IS DISTINCT FROM expected_native", "IS DISTINCT FROM " + native)
                .replace("IS DISTINCT FROM expected_tools", "IS DISTINCT FROM " + tools)
                .replace("jsonb_typeof(children)", "jsonb_typeof(NEW.body->'child_result_ids')")
            )
            sql = (
                "WITH roots AS (SELECT * FROM jsonb_populate_record(NULL::public."  # noqa: S608 -- fixed table names and installed clause
                + root_table
                + ",CAST(:root AS jsonb))), "
                "attempts AS (SELECT * FROM jsonb_populate_record(NULL::public."
                + attempt_table
                + ",CAST(:attempt AS jsonb))) SELECT ("
                + prefix
                + ") FROM "
                "jsonb_populate_record(NULL::public." + result_table + ",CAST(:row AS jsonb)) NEW "
                "LEFT JOIN roots root ON (root.tenant_id,root.id)="
                "(NEW.tenant_id,NEW.registration_id) LEFT JOIN attempts admitted "
                "ON (admitted.tenant_id,admitted.id)=(NEW.tenant_id,NEW.attempt_id)"
            )
            params = {
                "root": json.dumps(row_payload(root), default=str),
                "attempt": json.dumps(row_payload(admitted), default=str),
                "definition": json.dumps(definition),
                "kind": "skill_run" if skill else "tool_call",
            }

            async def rejects(row: dict[str, Any]) -> bool:
                value = await c.scalar(text(sql), {**params, "row": json.dumps(row, default=str)})
                assert isinstance(value, bool)
                return value

            row = row_payload(result)
            assert not await rejects(row)
            for field in ("tenant_id", "task_id", "registration_id", "attempt_id"):
                changed = deepcopy(row)
                changed[field] = str(uuid4())
                assert await rejects(changed)
            for field, value in (
                ("schema_version", 3),  # Envelope stays v1; V3 is the capability/output contract.
                ("capability", {}),
                ("native_attempt", {}),
                ("output_schema_checksum", "f" * 64),
                ("implementation_digest", "f" * 64),
                (
                    "output",
                    {"artifact_id": str(uuid4()), "artifact_version": 1, "checksum": "f" * 64},
                ),
            ):
                changed = deepcopy(row)
                changed["body"][field] = value
                assert await rejects(changed)
    finally:
        await engine.dispose()


async def file_catalog(c: AsyncConnection) -> tuple[list[Any], list[Any]]:
    names = list(MIGRATION.updated_bodies())
    functions = (
        await c.execute(
            text(
                "SELECT proname,oid::bigint,proowner::bigint,prolang::bigint,prosecdef,"
                "proleakproof,provolatile,proparallel,proconfig,proacl::text,prosrc "
                "FROM pg_proc WHERE pronamespace='public'::regnamespace "
                "AND proname=ANY(CAST(:names AS text[])) ORDER BY proname"
            ),
            {"names": names},
        )
    ).all()
    triggers = (
        await c.execute(
            text(
                "SELECT oid,tgname,tgfoid,tgtype,tgenabled,tgdeferrable,tginitdeferred "
                "FROM pg_trigger WHERE tgfoid IN (SELECT oid FROM pg_proc "
                "WHERE pronamespace='public'::regnamespace "
                "AND proname=ANY(CAST(:names AS text[]))) ORDER BY oid"
            ),
            {"names": names},
        )
    ).all()
    assert len(functions) == len(triggers) == 3
    return list(functions), list(triggers)


async def test_0088_actual_replacements_preserve_function_and_trigger_identity() -> None:
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as c:
            head = await file_catalog(c)
            for name, before in MIGRATION.original_bodies().items():
                after = MIGRATION.updated_bodies()[name]
                if name == MIGRATION.DELIVERY:
                    after = DELIVERY_HEAD.updated_body()
                assert next(row for row in head[0] if row.proname == name).prosrc == after
                with pytest.raises(DBAPIError, match="Unexpected original"):
                    async with c.begin_nested():
                        await c.exec_driver_sql(HELPER.replacement_sql(name, before, after))
                assert await file_catalog(c) == head
                await c.exec_driver_sql(HELPER.replacement_sql(name, after, before))
                reverted = await file_catalog(c)
                row = next(row for row in reverted[0] if row.proname == name)
                original = next(row for row in head[0] if row.proname == name)
                assert row[:-1] == original[:-1] and row.prosrc == before
                assert reverted[1] == head[1]
                await c.exec_driver_sql(HELPER.replacement_sql(name, before, after))
                assert await file_catalog(c) == head
            await c.rollback()
            assert await file_catalog(c) == head
    finally:
        await engine.dispose()


async def test_0088_exact_downgrade_query_detects_each_new_history_port() -> None:
    """Typed SELECT ports for both branches; saved delivery history is tested separately."""
    guard = MIGRATION.DOWNGRADE_GUARD
    assert guard.count("    IF ") == 1 and guard.count(" THEN") == 1
    predicate = guard.split("    IF ", 1)[1].split(" THEN", 1)[0].replace("public.", "")
    sql = (
        "WITH file_tool_dispatches AS (SELECT * FROM jsonb_populate_recordset("  # noqa: S608 -- fixed table types and exact migration predicate
        "NULL::public.file_tool_dispatches,CAST(:dispatches AS jsonb))), "
        "activity_operations AS (SELECT * FROM jsonb_populate_recordset("
        "NULL::public.activity_operations,CAST(:operations AS jsonb))) SELECT (" + predicate + ")"
    )
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as c:
            for version in (1, 2, 3, 4):
                dispatches = [
                    {"body": {"binding_id": f"gridcrew.m3.artifact.inspect.tool.v{version}"}}
                ]
                assert await c.scalar(
                    text(sql), {"dispatches": json.dumps(dispatches), "operations": "[]"}
                ) == (version == 3)
                operations = [
                    {
                        "operation_type": "agent_delivery",
                        "external_receipt": {
                            "content_summary": {
                                "profile": f"gridcrew.task.agent.delivery.v{version}"
                            }
                        },
                    }
                ]
                assert await c.scalar(
                    text(sql), {"dispatches": "[]", "operations": json.dumps(operations)}
                ) == (version == 4)
    finally:
        await engine.dispose()


async def test_new_delivery_v4_history_blocks_0088_downgrade_before_ddl(context: Context) -> None:
    """Actual pending operation row; the incomplete deferred delivery graph is rolled back."""
    async with context.engine.connect() as c:
        transaction = await c.begin()
        try:
            params = {**context.ids, "task": uuid4(), "operation": uuid4(), "key": uuid4().hex}
            await c.execute(
                text(
                    "INSERT INTO tasks (id,tenant_id,organization_id,workspace_id,business_key,"
                    "requester_principal_id,owner_principal_id,employee_release_id,goal,risk_level,"
                    "input_manifest,input_digest) VALUES (:task,:tenant,:organization,:workspace,"
                    ":key,:owner,:owner,:release,'0088 rollback-only history fixture','low',"
                    "'{}'::jsonb,:sha)"
                ),
                {**params, "sha": payload_checksum({})},
            )
            await c.execute(
                text(
                    "INSERT INTO activity_operations (tenant_id,operation_id,task_id,"
                    "operation_type,target_type,target_id,request_hash,state,"
                    "external_receipt,first_run_id) VALUES "
                    "(:tenant,:operation,:task,'agent_delivery','task',:task,:sha,'claimed',"
                    "CAST(:receipt AS jsonb),'0088-unexecuted-history-port')"
                ),
                {
                    **params,
                    "sha": "a" * 64,
                    "receipt": json.dumps(
                        {"content_summary": {"profile": "gridcrew.task.agent.delivery.v4"}}
                    ),
                },
            )
            before = await file_catalog(c)
            with pytest.raises(DBAPIError, match="history prevents downgrade") as rejected:
                async with c.begin_nested():
                    await c.exec_driver_sql(MIGRATION.DOWNGRADE_GUARD)
            assert getattr(rejected.value.orig, "sqlstate", None) == "23514"
            assert await file_catalog(c) == before
        finally:
            await transaction.rollback()
