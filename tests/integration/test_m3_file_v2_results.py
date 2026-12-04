"""Real PostgreSQL installed predicates over production V1/V2 row-shaped ports.

Production dispatch/result producers generate each port with explicit SQL/native/blob
unit doubles. This verifies installed SQL expressions and types, not persisted formal
Task/result facts, Temporal execution, real model evaluation, or passing M3 cases.
"""

import asyncio
import json
from copy import deepcopy
from importlib import import_module
from typing import Any

import pytest
from gridcrew_persistence.capability_attempt_models import ToolCallAttempt
from gridcrew_persistence.capability_models import ToolCall
from gridcrew_persistence.capability_result_models import ToolCallResult
from gridcrew_persistence.file_tool_dispatch_models import FileToolDispatchRecord
from gridcrew_persistence.models import ActivityOperation
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from tests.fixtures.m3_file_results import file_result_fixture
from tests.fixtures.m3_file_v2_results import file_result_fixture_v2
from tests.integration.test_m3_registry_migrations import M3_HEAD, migrate, owned_url

pytestmark = pytest.mark.integration
MIGRATION = import_module("migrations.versions.0088_m3_file_v3_result_graph")
DELIVERY_HEAD = import_module("migrations.versions.0111_m3_delivery_review")
V2_MIGRATION = import_module("migrations.versions.0075_m3_file_v2_result_graph")


def row_payload(row: Any) -> dict[str, Any]:
    return {column.name: getattr(row, column.name) for column in row.__table__.columns}


async def dispatch_rejects(connection: AsyncConnection, body: str, rows: dict[str, Any]) -> bool:
    start = "IF root.id IS NULL"
    end = " THEN\n        RAISE EXCEPTION 'file Tool dispatch graph differs'"
    assert body.count(start) == body.count(end) == 1
    predicate = "root.id IS NULL" + body.split(start, 1)[1].split(end, 1)[0]
    predicate = (
        predicate.replace("body->", "NEW.body->")
        .replace("definition->", "version.definition->")
        .replace("FROM capability", "FROM selected.capability")
    )
    relations = ("tool_calls", "tool_call_attempts", "activity_operations", "tool_versions")
    ports = [
        f"{name} AS (SELECT * FROM jsonb_populate_recordset("  # noqa: S608 -- fixed catalog types
        f"NULL::public.{name},CAST(:{name} AS jsonb)))"
        for name in relations
    ]
    sql = (
        "WITH " + ",".join(ports) + " SELECT (" + predicate + ") "  # noqa: S608 -- installed exact predicate
        "FROM jsonb_populate_record(NULL::public.file_tool_dispatches,CAST(:new_row AS jsonb)) NEW "
        "LEFT JOIN tool_calls root ON (root.tenant_id,root.id)=(NEW.tenant_id,NEW.registration_id) "
        "LEFT JOIN tool_call_attempts admitted ON "
        "(admitted.tenant_id,admitted.id)=(NEW.tenant_id,NEW.attempt_id) "
        "LEFT JOIN activity_operations operation ON "
        "(operation.tenant_id,operation.operation_id)=(NEW.tenant_id,root.operation_id) "
        "LEFT JOIN LATERAL (SELECT snapshot->'definition' AS definition FROM tool_versions "
        "WHERE (tenant_id,object_id,version)="
        "(NEW.tenant_id,root.capability_id,root.capability_version)) "
        "version ON true "
        "LEFT JOIN LATERAL (SELECT CASE WHEN root.parent_skill_run_id IS NULL "
        "THEN root.snapshot->'step'->'capability' ELSE root.snapshot->'tool' END AS capability) "
        "selected ON true"
    )
    value = await connection.scalar(
        text(sql), {k: json.dumps(v, default=str) for k, v in rows.items()}
    )
    assert isinstance(value, bool)
    return value


async def result_rejects(connection: AsyncConnection, source: str, rows: dict[str, Any]) -> bool:
    start = "    IF definition->>'binding_id'"
    end = " THEN\n        RAISE EXCEPTION 'file Tool result requires its actual dispatch'"
    assert source.count(start) == source.count(end) == 1
    predicate = "definition->>'binding_id'" + source.split(start, 1)[1].split(end, 1)[0]
    predicate = predicate.replace("definition->", "CAST(:definition AS jsonb)->")
    sql = (
        "WITH file_tool_dispatches AS (SELECT * FROM jsonb_populate_recordset("  # noqa: S608 -- fixed catalog and installed SQL
        "NULL::public.file_tool_dispatches,CAST(:dispatches AS jsonb))) "
        "SELECT (" + predicate + ") FROM "
        "jsonb_populate_record(NULL::public.tool_call_results,CAST(:new_row AS jsonb)) NEW"
    )
    value = await connection.scalar(
        text(sql), {k: json.dumps(v, default=str) for k, v in rows.items()}
    )
    assert isinstance(value, bool)
    return value


@pytest.mark.parametrize("version", [1, 2])
async def test_installed_file_predicates_accept_actual_versioned_ports_and_reject_tamper(
    monkeypatch: pytest.MonkeyPatch, version: int
) -> None:
    if version == 2:
        modern = await file_result_fixture_v2(monkeypatch, nested=False)
        await modern.publisher.capture(await modern.gateway.execute(modern.request))
        call = modern.f
    else:
        legacy = await file_result_fixture(monkeypatch)
        await legacy.publisher.capture(await legacy.gateway.execute(legacy.request))
        call = legacy.f
    original = call.f.rows
    dispatch = original[FileToolDispatchRecord][0]
    tool = original[ToolCall][0]
    definition = call.f.f.d.records[tool.capability_id].definition.to_payload()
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
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            bodies = MIGRATION.updated_bodies()
            bodies[MIGRATION.DELIVERY] = DELIVERY_HEAD.updated_body()
            for name, expected in bodies.items():
                assert (
                    await connection.scalar(
                        text("SELECT prosrc FROM pg_proc WHERE oid=CAST(:name AS regprocedure)"),
                        {"name": "public." + name + "()"},
                    )
                    == expected
                )
            assert not await dispatch_rejects(connection, bodies[MIGRATION.DISPATCH], rows)
            assert not await result_rejects(connection, bodies[MIGRATION.RESULT], result_rows)
            damaged = deepcopy(result_rows)
            damaged["dispatches"] = []
            assert await result_rejects(connection, bodies[MIGRATION.RESULT], damaged)
            damaged = deepcopy(result_rows)
            damaged["dispatches"][0]["body"]["binding_id"] = "gridcrew.m3.artifact.inspect.tool.v99"
            assert await result_rejects(connection, bodies[MIGRATION.RESULT], damaged)
            for key, value in (
                ("binding_id", "invalid"),
                ("timeout_seconds", 301),
                ("parameter_checksum", "invalid"),
            ):
                damaged = deepcopy(rows)
                damaged["new_row"]["body"][key] = value
                assert await dispatch_rejects(connection, bodies[MIGRATION.DISPATCH], damaged)
            if version == 2:
                assert await dispatch_rejects(
                    connection, V2_MIGRATION.original_bodies()[MIGRATION.DISPATCH], rows
                )
                for invalid in (1, "2", None):
                    damaged = deepcopy(rows)
                    damaged["new_row"]["body"]["schema_version"] = invalid
                    assert await dispatch_rejects(connection, bodies[MIGRATION.DISPATCH], damaged)
    finally:
        await engine.dispose()


async def test_installed_delivery_profile_guard_preserves_legacy_and_admits_v5() -> None:
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            source = await connection.scalar(
                text(
                    "SELECT prosrc FROM pg_proc WHERE oid="
                    "'public.gridcrew_task_agent_delivery_graph()'::regprocedure"
                )
            )
            assert isinstance(source, str) and source == DELIVERY_HEAD.updated_body()
            predicate = MIGRATION.NEW_DELIVERY.replace(
                DELIVERY_HEAD.OLD_PROFILE, DELIVERY_HEAD.NEW_PROFILE, 1
            ).removeprefix("OR ")
            sql = "SELECT (" + predicate + ") FROM "  # noqa: S608 -- exact migration clause
            sql += (
                "jsonb_populate_record(NULL::public.activity_operations,"
                "CAST(:operation AS jsonb)) operation"
            )
            for profile in ("v1", "v2", "v3", "v4", "v5", "v6", None):
                value = None if profile is None else "gridcrew.task.agent.delivery." + profile
                operation = {"external_receipt": {"content_summary": {"profile": value}}}
                rejected = await connection.scalar(text(sql), {"operation": json.dumps(operation)})
                assert rejected == (profile not in {"v1", "v2", "v3", "v4", "v5"})
    finally:
        await engine.dispose()
