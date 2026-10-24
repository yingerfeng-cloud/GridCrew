"""Actual PostgreSQL constraints; SQL fixtures are not model/execution evidence."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from alembic.operations import Operations
from alembic.runtime.environment import EnvironmentContext
from alembic.script import ScriptDirectory
from asyncpg import PostgresError  # type: ignore[import-untyped]
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.registry_models import VERSION_TABLES
from sqlalchemy import Connection, inspect, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from scripts.m3_database_support import (
    inspect_owned_database,
    local_docker_command,
    migration_head,
    require_runtime_database_url,
)
from tests.integration.test_m2_task_delivery import _seed_task_source

ROOT = Path(__file__).resolve().parents[2]
M2_HEAD = "0016_m2_worker_build_scope"
M3_HEAD = migration_head(ROOT)


@pytest.mark.integration
@pytest.mark.parametrize("source_count", [0, 1, 2, 31])
async def test_actual_task_preparation_graph_preserves_goal_and_all_source_references(
    source_count: int,
) -> None:
    """Actual migrated SQL expression; JSON ports are not whole-Task or provider proof."""
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            body = await connection.scalar(
                text(
                    "SELECT pg_get_functiondef("
                    "'gridcrew_task_agent_preparation_graph()'::regprocedure)"
                )
            )
            marker = "AND b->'inputs'->'input_references'="
            assert body.count(marker) == 1
            expression = body.split(marker, 1)[1].split("AND (NOT", 1)[0].strip()
            refs = [
                {
                    "artifact_id": str(uuid4()),
                    "artifact_version": index + 1,
                    "checksum": payload_checksum({"synthetic_reference": index}),
                }
                for index in range(source_count + 1)
            ]
            actual = await connection.scalar(
                text(
                    "SELECT "  # noqa: S608 -- exact installed migration expression in owned DB
                    + expression
                    + " FROM (SELECT CAST(:manifest AS jsonb) AS input_manifest) t"
                ),
                {"manifest": json.dumps({"goal_input": refs[0], "sources": refs[1:]})},
            )
            assert actual == refs
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.parametrize("humans", [0, 1, 2])
async def test_native_evaluation_task_manifest_matches_all_cases_and_frozen_humans(
    humans: int,
) -> None:
    """Actual SQL helper used by the Run guard; corpus/IAM/assets are explicit software ports."""
    from gridcrew_contracts.evaluation_runs import evaluation_case_task_manifest
    from gridcrew_contracts.task_agent_assignments import TaskAgentHumanAssignment
    from gridcrew_persistence.evaluation_runs import SqlEvaluationRunStore

    from tests.fixtures.m3_evaluation_runs import EvaluationRunFixture

    f = EvaluationRunFixture()
    source = await f.authority.prepare(f.subject, f.request_run)
    snapshot = SqlEvaluationRunStore._snapshot(uuid4(), source)
    assignment = (
        TaskAgentHumanAssignment(
            approver_principal_id=uuid4(),
            escalation_principal_id=uuid4() if humans == 2 else None,
        )
        if humans
        else None
    )
    snapshot = snapshot.model_copy(update={"human_approval": assignment})
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            body = await connection.scalar(
                text("SELECT pg_get_functiondef('gridcrew_evaluation_run_graph()'::regprocedure)")
            )
            assert "manifest:=gridcrew_evaluation_task_manifest(r.snapshot,c,expected_refs," in body
            for case in snapshot.cases:
                for approval in (False, True):
                    actual = await connection.scalar(
                        text(
                            "SELECT gridcrew_evaluation_task_manifest(CAST(:snapshot AS jsonb),"
                            "CAST(:case AS jsonb),CAST(:sources AS jsonb),:approval)"
                        ),
                        {
                            "snapshot": snapshot.model_dump_json(),
                            "case": case.model_dump_json(),
                            "sources": json.dumps(
                                [r.model_dump(mode="json") for r in case.sources]
                            ),
                            "approval": approval,
                        },
                    )
                    expected = evaluation_case_task_manifest(
                        snapshot, case, require_approval=approval
                    ).model_dump(mode="json")
                    assert actual == expected
                    if assignment is not None:
                        assert actual["approver_principal_id"] == str(
                            assignment.approver_principal_id
                        )
                    else:
                        assert "approver_principal_id" not in actual
    finally:
        await engine.dispose()


@pytest.mark.integration
async def test_evaluation_native_transport_guards_are_installed() -> None:
    """Prepared PostgreSQL catalog assertion; Docker/database execution remains deferred."""
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            assert await connection.scalar(
                text(
                    "SELECT tgdeferrable AND tginitdeferred FROM pg_trigger "
                    "WHERE tgname='evaluation_run_native_intent'"
                )
            )
            names = set(
                (
                    await connection.execute(
                        text(
                            "SELECT tgname FROM pg_trigger WHERE "
                            "tgrelid='temporal_dispatch_records'::regclass AND NOT tgisinternal"
                        )
                    )
                ).scalars()
            )
            assert {"evaluation_intent_source", "evaluation_intent_immutable"} <= names
            index = await connection.scalar(
                text("SELECT indexdef FROM pg_indexes WHERE indexname='uq_temporal_evaluation_run'")
            )
            assert "UNIQUE INDEX" in index and "evaluation" in index
    finally:
        await engine.dispose()


@pytest.mark.integration
async def test_evaluation_results_have_exact_scoped_keys_and_deferred_complete_graph() -> None:
    """Prepared only; actual PostgreSQL verification remains explicitly paused."""
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            for table, prefix in (
                ("evaluation_results", "evaluation_result"),
                ("evaluation_case_results", "evaluation_case_result"),
                ("evaluation_round_results", "evaluation_round_result"),
            ):
                keys = await connection.run_sync(
                    lambda sync, name: inspect(sync).get_foreign_keys(name), table
                )
                assert keys and all(k["constrained_columns"][0] == "tenant_id" for k in keys)
                assert await connection.scalar(
                    text(
                        "SELECT tgdeferrable AND tginitdeferred FROM pg_trigger WHERE tgname=:name"
                    ),
                    {"name": prefix + "_graph"},
                )
                assert (
                    await connection.scalar(
                        text("SELECT count(*) FROM pg_trigger WHERE tgname=:name"),
                        {"name": prefix + "_immutable"},
                    )
                    == 1
                )
            graph = await connection.scalar(
                text(
                    "SELECT pg_get_functiondef('gridcrew_evaluation_result_graph()'::regprocedure)"
                )
            )
            assert all(v in graph for v in ("<>180", "<>3", "<>60", "evaluation_judgment_v1"))
            guard = await connection.scalar(
                text(
                    "SELECT pg_get_functiondef("
                    "'gridcrew_evaluation_result_evidence_immutable()'::regprocedure)"
                )
            )
            assert "OLD.source_kind" in guard and "NEW.source_kind" in guard
    finally:
        await engine.dispose()


@pytest.mark.integration
async def test_document_transport_has_scoped_keys_and_atomic_immutable_guards() -> None:
    """Prepared catalog check; not run while PostgreSQL/Docker verification is deferred."""
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            fks = await connection.run_sync(
                lambda sync: inspect(sync).get_foreign_keys("document_transport_observations")
            )
            assert len(fks) == 9 and all(f["constrained_columns"][0] == "tenant_id" for f in fks)
            names = set(
                await connection.scalars(
                    text(
                        "SELECT tgname FROM pg_trigger WHERE "
                        "tgrelid='document_transport_observations'::regclass AND NOT tgisinternal"
                    )
                )
            )
            assert {"trg_document_transport_graph", "trg_document_transport_guard"} <= names
            assert await connection.scalar(
                text(
                    "SELECT tgdeferrable AND tginitdeferred FROM pg_trigger "
                    "WHERE tgname='trg_document_transport_result'"
                )
            )
            graph = await connection.scalar(
                text(
                    "SELECT pg_get_functiondef('gridcrew_document_transport_graph()'::regprocedure)"
                )
            )
            assert all(
                v in graph
                for v in (
                    "sent.checksum",
                    "result.output_checksum",
                    "raw_size_bytes",
                    "server_receipt_id",
                )
            )
    finally:
        await engine.dispose()


@pytest.mark.integration
async def test_evaluation_assignment_tables_have_scoped_keys_and_immutable_graph_guards() -> None:
    """Prepared catalog verification; not run while Docker verification is deferred."""
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            for table in (
                "evaluation_case_inputs",
                "evaluation_runs",
                "evaluation_rounds",
                "evaluation_case_tasks",
            ):
                triggers = set(
                    await connection.scalars(
                        text(
                            "SELECT tgname FROM pg_trigger WHERE tgrelid=to_regclass(:table) "
                            "AND NOT tgisinternal"
                        ),
                        {"table": table},
                    )
                )
                assert f"trg_{table}_immutable" in triggers
                fks = await connection.run_sync(
                    lambda sync, name: inspect(sync).get_foreign_keys(name), table
                )
                assert fks and all(fk["constrained_columns"][0] == "tenant_id" for fk in fks)
            assert await connection.scalar(
                text(
                    "SELECT tgdeferrable AND tginitdeferred FROM pg_trigger "
                    "WHERE tgname='trg_evaluation_run_graph'"
                )
            )
            body = await connection.scalar(
                text("SELECT pg_get_functiondef('gridcrew_evaluation_run_graph()'::regprocedure)")
            )
            assert all(
                name in body
                for name in (
                    "model_budget_task_bindings",
                    "task_input_artifacts",
                    "employee_release_evaluation_bindings",
                    "temporal_dispatch_records",
                )
            )
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.parametrize("case", ["unknown-case", "source_cite-N01"])
async def test_case_input_cannot_be_forged_without_frozen_scoped_artifact(case: str) -> None:
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.begin() as connection:
            with pytest.raises(DBAPIError, match="differs from frozen scoped bytes"):
                async with connection.begin_nested():
                    await connection.execute(
                        text(
                            "INSERT INTO evaluation_case_inputs (tenant_id,dataset_id,"
                            "dataset_version,case_id,artifact_id,artifact_version,checksum,"
                            "preset_checksum,created_by,created_at) VALUES "
                            "(:tenant,:dataset,1,:case,:artifact,1,:sha,:sha,:actor,now())"
                        ),
                        {
                            "tenant": uuid4(),
                            "dataset": uuid4(),
                            "case": case,
                            "artifact": uuid4(),
                            "sha": "a" * 64,
                            "actor": uuid4(),
                        },
                    )
    finally:
        await engine.dispose()


@pytest.mark.integration
async def test_model_preparation_guards_are_installed() -> None:
    """Prepared only while Docker verification remains deferred."""
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            names = set(
                await connection.scalars(
                    text(
                        "SELECT tgname FROM pg_trigger "
                        "WHERE tgrelid='activity_operations'::regclass "
                        "AND NOT tgisinternal"
                    )
                )
            )
            assert {"trg_model_preparation_graph", "trg_model_preparation_guard"} <= names
            body = await connection.scalar(
                text(
                    "SELECT pg_get_functiondef('gridcrew_model_preparation_graph()'::regprocedure)"
                )
            )
            assert "model_budget_reservations" in body and "model_account_price_v1" in body
            assert await connection.scalar(
                text(
                    "SELECT tgdeferrable AND tginitdeferred FROM pg_trigger "
                    "WHERE tgname='trg_model_preparation_graph'"
                )
            )
    finally:
        await engine.dispose()


@pytest.mark.integration
async def test_agent_decision_evidence_triggers_are_installed() -> None:
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    async with engine.connect() as connection:
        names = set(
            await connection.scalars(
                text(
                    "SELECT tgname FROM pg_trigger WHERE tgrelid='evidence'::regclass "
                    "AND NOT tgisinternal"
                )
            )
        )
        assert {"trg_agent_decision_evidence_graph", "trg_agent_decision_evidence_guard"} <= names
        body = await connection.scalar(
            text(
                "SELECT pg_get_functiondef("
                "'gridcrew_agent_decision_evidence_graph()'::regprocedure)"
            )
        )
        assert "model_call_receipts" in body and "model_call_send_bindings" in body
    await engine.dispose()


@pytest.mark.integration
async def test_agent_validation_cannot_be_forged_without_actual_model_graph() -> None:
    """Prepared PostgreSQL counterexample; not run while Docker verification is deferred."""
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    ids, _ = await _seed_task_source(engine)
    now = datetime.now(UTC)
    evidence_id = uuid4()
    details = {
        "profile": "gridcrew.agent.decision-validation.v1",
        "tenant_id": str(ids["tenant"]),
        "task_id": str(uuid4()),
        "call_id": str(uuid4()),
        "receipt_id": str(uuid4()),
        "receipt_checksum": "a" * 64,
        "observation_evidence_id": str(uuid4()),
        "observation_evidence_checksum": "a" * 64,
        "input_evidence_id": str(uuid4()),
        "input_evidence_checksum": "a" * 64,
        "request_hash": "a" * 64,
        "candidate_checksum": "a" * 64,
        "checker_checksum": "a" * 64,
        "result": "invalid",
        "reason_code": "agent.invalid",
        "parsed_decision_checksum": None,
        "requires_approval": None,
        "checked_at": now.isoformat(),
        "body_checksum": "a" * 64,
        "body_bytes": 1,
        "object_key": "test/nonexistent.bin",
        "identity": {
            "context_checksum": "a" * 64,
            "release_checksum": "a" * 64,
            "input_digest": "a" * 64,
            "input_revision": 1,
            "run_generation": 1,
        },
    }
    try:
        async with engine.begin() as connection:
            with pytest.raises(DBAPIError, match="differs from model input/response graph"):
                async with connection.begin_nested():
                    await connection.execute(
                        text(
                            "INSERT INTO evidence (id,tenant_id,organization_id,workspace_id,"
                            "source_kind,source,request_id,service_or_model_version,data_time,checksum,"
                            "verification_status,verification_details,schema_version,actor_id,"
                            "correlation_id,trace_id) VALUES (:id,:tenant,:organization,:workspace,"
                            "'agent_decision_validation_v1','gridcrew.agent-runtime.decision-validation.v1',"
                            ":request_id,:checker,:now,:sha,'verified',CAST(:details AS jsonb),1,"
                            ":actor,'native-test','native-test')"
                        ),
                        {
                            "id": evidence_id,
                            "tenant": ids["tenant"],
                            "organization": ids["organization"],
                            "workspace": ids["workspace"],
                            "request_id": str(evidence_id),
                            "checker": "a" * 64,
                            "now": now,
                            "sha": payload_checksum(details),
                            "details": json.dumps(details),
                            "actor": ids["owner"],
                        },
                    )
            assert (
                await connection.scalar(
                    text("SELECT count(*) FROM evidence WHERE id=:id"), {"id": evidence_id}
                )
                == 0
            )
    finally:
        await engine.dispose()


def owned_url() -> str:
    value = os.environ.get("GRIDCREW_M3_S1_TEST_DATABASE_URL")
    if not value:
        pytest.skip("explicit owned M3-S1 database URL required")
    run = os.environ.get("GRIDCREW_M3_S1_TEST_RUN_ID", "")
    container = os.environ.get("GRIDCREW_M3_S1_TEST_CONTAINER_ID", "")
    docker_path = shutil.which("docker")
    if docker_path is None:
        pytest.fail("Docker is required to verify the owned M3-S1 database")
    try:
        inspect_owned_database(
            local_docker_command(
                docker_path, os.environ.get("GRIDCREW_M3_DATABASE_DOCKER_ENDPOINT")
            ),
            value,
            run,
            container,
        )
    except (OSError, ValueError):
        pytest.fail("M3 migration target is not the exact owned local PostgreSQL")
    return value


def owned_runtime_url() -> str:
    migration = owned_url()
    try:
        return require_runtime_database_url(
            migration, os.environ.get("GRIDCREW_M3_S1_TEST_RUNTIME_DATABASE_URL", "")
        )
    except ValueError:
        pytest.fail("the exact owned database runtime connection is required")


def migrate(url: str, target: str) -> None:
    config = Config(ROOT / "migrations/alembic.ini")
    previous = os.environ.get("GRIDCREW_DATABASE_URL")
    os.environ["GRIDCREW_DATABASE_URL"] = url
    try:
        command.upgrade(config, target)
    finally:
        if previous is None:
            os.environ.pop("GRIDCREW_DATABASE_URL", None)
        else:
            os.environ["GRIDCREW_DATABASE_URL"] = previous


def run_downgrade_guard(connection: Connection, revision: str) -> None:
    """Exercise the target guard without an unrelated newer history guard masking it."""
    assert revision in {"0020_m3_knowledge_manifest", "0021_m3_environment_snapshot"}
    config = Config(ROOT / "migrations/alembic.ini")
    script = ScriptDirectory.from_config(config)
    with EnvironmentContext(config, script) as environment:
        environment.configure(connection=connection)
        with Operations.context(environment.get_context()):
            script.get_revision(revision).module.downgrade()


async def original_columns(connection: AsyncConnection) -> dict[str, list[str]]:
    return await connection.run_sync(
        lambda sync: {
            name: [column["name"] for column in inspect(sync).get_columns(name)]
            for name in inspect(sync).get_table_names()
            if name != "alembic_version"
        }
    )


async def m2_facts_digest(
    connection: AsyncConnection, columns: dict[str, list[str]] | None = None
) -> str:
    columns = columns if columns is not None else await original_columns(connection)
    result = {}
    quote = connection.dialect.identifier_preparer.quote
    for name, fields in sorted(columns.items()):
        projection = ", ".join(quote(field) for field in fields)
        # Catalog-quoted identifiers, retaining every original column and row.
        values = await connection.execute(
            text(
                f"SELECT row_to_json(t)::text FROM (SELECT {projection} FROM {quote(name)}) t"  # noqa: S608
            )
        )
        result[name] = sorted(values.scalars())
    return hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()


@pytest.mark.integration
def test_empty_upgrade_and_m2_upgrade_preserve_all_existing_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = owned_url()
    monkeypatch.setenv("GRIDCREW_DATABASE_URL", url)
    config = Config(ROOT / "migrations/alembic.ini")
    command.upgrade(config, M3_HEAD)
    command.check(config)
    command.downgrade(config, "base")
    command.upgrade(config, M3_HEAD)
    command.downgrade(config, M2_HEAD)

    async def seed_and_digest() -> tuple[str, dict[str, list[str]]]:
        engine = create_async_engine(url)
        await _seed_task_source(engine)
        async with engine.connect() as connection:
            columns = await original_columns(connection)
            digest = await m2_facts_digest(connection, columns)
        await engine.dispose()
        return digest, columns

    before, columns = asyncio.run(seed_and_digest())
    command.upgrade(config, M3_HEAD)
    command.check(config)

    async def check_original_and_new_tables() -> None:
        engine = create_async_engine(url)
        async with engine.connect() as connection:
            names = await connection.run_sync(lambda sync: set(inspect(sync).get_table_names()))
            assert set(VERSION_TABLES) | set(VERSION_TABLES.values()) <= names
            after = await m2_facts_digest(connection, columns)
            assert before == after
        await engine.dispose()

    asyncio.run(check_original_and_new_tables())


async def seed_object(
    connection: AsyncConnection,
    stable: str,
    ids: dict[str, UUID],
    *,
    organization: UUID | None = None,
    workspace: UUID | None = None,
) -> UUID:
    assert stable in VERSION_TABLES.values()
    object_id = uuid4()
    await connection.execute(
        text(
            f"INSERT INTO {stable} (id, tenant_id, owner_principal_id, business_key, name, "  # noqa: S608 -- catalog-quoted or fixed allowlist identifier
            "organization_id, workspace_id, created_by, updated_by) VALUES "
            "(:id, :tenant, :owner, :key, 'SQL guard fixture', :org, :workspace, :owner, :owner)"
        ),
        {
            "id": object_id,
            "tenant": ids["tenant"],
            "owner": ids["owner"],
            "key": str(object_id),
            "org": organization,
            "workspace": workspace,
        },
    )
    return object_id


def registry_snapshot(
    kind: str,
    object_id: UUID,
    ids: dict[str, UUID],
    *,
    dependencies: Sequence[Mapping[str, object]] | None = None,
) -> dict[str, object]:
    return {
        "kind": kind,
        "object_id": str(object_id),
        "version": 1,
        "scope": {"tenant_id": str(ids["tenant"]), "organization_id": None, "workspace_id": None},
        "definition": {
            "input_schema": {"type": "object"},
            "output_schema": {"type": "object"},
            "binding_id": "sql.fixture.v1",
            "implementation_digest": "a" * 64,
            "dependencies": dependencies or [],
        },
    }


@pytest.mark.integration
@pytest.mark.parametrize(
    "kind,stable,versions",
    [
        ("skill", "skills", "skill_versions"),
        ("workflow", "workflow_definitions", "workflow_definition_versions"),
        ("tool", "tools", "tool_versions"),
        ("connector", "connectors", "connector_versions"),
    ],
)
async def test_registry_constraints_and_runtime_role_cannot_overwrite(
    kind: str, stable: str, versions: str
) -> None:
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    ids, _ = await _seed_task_source(engine)
    async with engine.connect() as connection:
        transaction = await connection.begin()
        object_id = await seed_object(connection, stable, ids)
        payload = registry_snapshot(kind, object_id, ids)
        statement = text(
            f"INSERT INTO {versions} "  # noqa: S608 -- fixed allowlist identifier
            "(tenant_id, object_id, version, snapshot, checksum, created_by) "
            "VALUES (:tenant, :id, 1, CAST(:snapshot AS jsonb), :checksum, :actor)"
        )
        parameters = {
            "tenant": ids["tenant"],
            "id": object_id,
            "snapshot": json.dumps(payload),
            "checksum": payload_checksum(payload),
            "actor": ids["owner"],
        }
        await connection.execute(statement, parameters)
        with pytest.raises(DBAPIError, match="immutable"):
            async with connection.begin_nested():
                await connection.execute(
                    text(f"UPDATE {versions} SET checksum = :sha WHERE object_id = :id"),  # noqa: S608 -- catalog-quoted or fixed allowlist identifier
                    {"sha": "c" * 64, "id": object_id},
                )
        with pytest.raises(DBAPIError, match="immutable"):
            async with connection.begin_nested():
                await connection.execute(
                    text(f"UPDATE {stable} SET workspace_id = :workspace WHERE id = :id"),  # noqa: S608 -- catalog-quoted or fixed allowlist identifier
                    {"workspace": ids["workspace"], "id": object_id},
                )
        with pytest.raises(IntegrityError):
            async with connection.begin_nested():
                await connection.execute(
                    text(f"UPDATE {stable} SET current_version = 999 WHERE id = :id"),  # noqa: S608 -- catalog-quoted or fixed allowlist identifier
                    {"id": object_id},
                )
        await transaction.commit()
    runtime = create_async_engine(owned_runtime_url())
    try:
        async with runtime.begin() as connection:
            assert await connection.scalar(text("SELECT current_user")) == "gridcrew"
            with pytest.raises(DBAPIError, match="permission denied"):
                async with connection.begin_nested():
                    await connection.execute(
                        text(f"UPDATE {versions} SET checksum = :sha WHERE object_id = :id"),  # noqa: S608 -- catalog-quoted or fixed allowlist identifier
                        {"sha": "c" * 64, "id": object_id},
                    )
            assert await connection.scalar(
                text(f"SELECT checksum FROM {versions} WHERE object_id = :id"),  # noqa: S608 -- fixed allowlist identifier
                {"id": object_id},
            ) == payload_checksum(payload)
    finally:
        await runtime.dispose()
    await engine.dispose()


@pytest.mark.integration
@pytest.mark.parametrize(
    "stable,versions",
    [
        ("model_policies", "model_policy_versions"),
        ("autonomy_policies", "autonomy_policy_versions"),
        ("memory_policies", "memory_policy_versions"),
        ("data_scope_policies", "data_scope_policy_versions"),
        ("prompt_templates", "prompt_template_versions"),
    ],
)
async def test_independent_policy_versions_are_immutable(stable: str, versions: str) -> None:
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    ids, _ = await _seed_task_source(engine)
    async with engine.connect() as connection:
        transaction = await connection.begin()
        object_id = await seed_object(connection, stable, ids)
        await connection.execute(
            text(
                f"INSERT INTO {versions} "  # noqa: S608 -- fixed test allowlist
                "(tenant_id, object_id, version, snapshot, checksum, created_by) "
                "VALUES (:tenant, :id, 1, '{}', :sha, :actor)"
            ),
            {
                "tenant": ids["tenant"],
                "id": object_id,
                "sha": payload_checksum({}),
                "actor": ids["owner"],
            },
        )
        with pytest.raises(DBAPIError, match="immutable"):
            async with connection.begin_nested():
                await connection.execute(
                    text(
                        f"DELETE FROM {versions} WHERE object_id = :id"  # noqa: S608
                    ),
                    {"id": object_id},
                )
        await transaction.rollback()
    await engine.dispose()


@pytest.mark.integration
async def test_knowledge_references_require_existing_matching_source_and_scope() -> None:
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    ids, source_checksum = await _seed_task_source(engine)
    async with engine.connect() as connection:
        transaction = await connection.begin()
        snapshot_id = await seed_object(
            connection,
            "knowledge_snapshots",
            ids,
            organization=ids["organization"],
            workspace=ids["workspace"],
        )
        await connection.execute(
            text(
                "INSERT INTO knowledge_snapshot_versions "
                "(tenant_id, object_id, version, snapshot, checksum, created_by) "
                "VALUES (:tenant, :id, 1, '{}', :sha, :actor)"
            ),
            {
                "tenant": ids["tenant"],
                "id": snapshot_id,
                "sha": payload_checksum({}),
                "actor": ids["owner"],
            },
        )
        insert = text(
            "INSERT INTO knowledge_snapshot_items "
            "(tenant_id, snapshot_id, snapshot_version, item_key, artifact_id, "
            "artifact_version, checksum, data_time, read_purpose) "
            "VALUES (:tenant, :snapshot, 1, :key, :artifact, :version, :sha, "
            "CURRENT_TIMESTAMP, 'evaluation_context')"
        )
        parameters = {
            "tenant": ids["tenant"],
            "snapshot": snapshot_id,
            "key": "valid",
            "artifact": ids["artifact"],
            "version": 1,
            "sha": source_checksum,
        }
        await connection.execute(insert, parameters)
        invalid_sources: list[dict[str, object]] = [
            {"artifact": uuid4()},
            {"sha": "f" * 64},
            {"version": None},
        ]
        for overrides in invalid_sources:
            with pytest.raises(DBAPIError):
                async with connection.begin_nested():
                    await connection.execute(
                        insert, {**parameters, "key": str(uuid4()), **overrides}
                    )
        tenant_snapshot = await seed_object(connection, "knowledge_snapshots", ids)
        await connection.execute(
            text(
                "INSERT INTO knowledge_snapshot_versions "
                "(tenant_id, object_id, version, snapshot, checksum, created_by) "
                "VALUES (:tenant, :id, 1, '{}', :sha, :actor)"
            ),
            {
                "tenant": ids["tenant"],
                "id": tenant_snapshot,
                "sha": payload_checksum({}),
                "actor": ids["owner"],
            },
        )
        with pytest.raises(DBAPIError, match="outside scope"):
            async with connection.begin_nested():
                await connection.execute(insert, {**parameters, "snapshot": tenant_snapshot})
        await transaction.rollback()
    await engine.dispose()


@pytest.mark.integration
async def test_connector_binding_rejects_fake_version_and_inline_credentials() -> None:
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    ids, _ = await _seed_task_source(engine)
    async with engine.connect() as connection:
        transaction = await connection.begin()
        environment_id = await seed_object(connection, "connector_environments", ids)
        for credential in ["env:M3_TEST_ONLY", "inline-fixture-value"]:
            with pytest.raises(DBAPIError):
                async with connection.begin_nested():
                    await connection.execute(
                        text(
                            "INSERT INTO connector_environment_bindings "
                            "(tenant_id, object_id, version, snapshot, checksum, created_by, "
                            "connector_id, connector_version, endpoint_allowlist, "
                            "endpoint_allowlist_checksum, credential_ref) "
                            "VALUES (:tenant, :id, 1, '{}', :sha, :actor, :connector, 1, "
                            "'[\"https://example.invalid\"]', :sha, :credential)"
                        ),
                        {
                            "tenant": ids["tenant"],
                            "id": environment_id,
                            "sha": "a" * 64,
                            "actor": ids["owner"],
                            "connector": uuid4(),
                            "credential": credential,
                        },
                    )
        await transaction.rollback()
    await engine.dispose()


@pytest.mark.integration
async def test_cross_tenant_organization_and_dependency_guards() -> None:
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    ids, _ = await _seed_task_source(engine)
    other, _ = await _seed_task_source(engine)
    async with engine.connect() as connection:
        transaction = await connection.begin()
        with pytest.raises(IntegrityError):
            async with connection.begin_nested():
                await seed_object(
                    connection,
                    "skills",
                    ids,
                    organization=ids["organization"],
                    workspace=other["workspace"],
                )
        object_id = await seed_object(connection, "skills", ids)
        for dep in [
            {
                "reference": {
                    "kind": "skill",
                    "object_id": str(uuid4()),
                    "version": 1,
                    "checksum": "a" * 64,
                    "scope": {"tenant_id": str(ids["tenant"])},
                }
            },
            {
                "reference": {
                    "kind": "skill",
                    "object_id": str(object_id),
                    "version": 1,
                    "checksum": "a" * 64,
                    "scope": {"tenant_id": str(other["tenant"])},
                }
            },
        ]:
            with pytest.raises(DBAPIError, match="missing, damaged or outside"):
                async with connection.begin_nested():
                    await connection.execute(
                        text(
                            "INSERT INTO skill_versions "
                            "(tenant_id, object_id, version, snapshot, checksum, created_by) "
                            "VALUES (:tenant, :id, 1, CAST(:body AS jsonb), :sha, :actor)"
                        ),
                        {
                            "tenant": ids["tenant"],
                            "id": object_id,
                            "body": json.dumps(
                                registry_snapshot("skill", object_id, ids, dependencies=[dep])
                            ),
                            "sha": "a" * 64,
                            "actor": ids["owner"],
                        },
                    )
        await transaction.rollback()
    await engine.dispose()


@pytest.mark.integration
async def test_downgrade_refuses_existing_registry_history(monkeypatch: pytest.MonkeyPatch) -> None:
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    ids, _ = await _seed_task_source(engine)
    async with engine.begin() as connection:
        await seed_object(connection, "skills", ids)
    monkeypatch.setenv("GRIDCREW_DATABASE_URL", url)
    with pytest.raises((DBAPIError, PostgresError), match="cannot discard M3"):
        await asyncio.to_thread(command.downgrade, Config(ROOT / "migrations/alembic.ini"), M2_HEAD)
    async with engine.connect() as connection:
        assert await connection.scalar(text("SELECT version_num FROM alembic_version")) == M3_HEAD
        assert (
            await connection.scalar(
                text("SELECT count(*) FROM skills WHERE tenant_id = :tenant"),
                {"tenant": ids["tenant"]},
            )
            == 1
        )
    await engine.dispose()
