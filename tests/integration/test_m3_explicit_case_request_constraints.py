"""0077 PostgreSQL guard fixtures; metadata statements are not real-source acceptance.

All native changes are inside rolled-back transactions. Dataset positives below
exercise statement guards only: the deferred twenty-source graph remains absent.
Scoped Artifact metadata is enough to test the CaseInput guard and immediate FKs;
no S3 bytes, model call, complete evaluation Run or source lineage is claimed.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import UTC, datetime
from importlib import import_module
from types import SimpleNamespace
from typing import Any, Literal, cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_catalog import PRESET_CHECKSUM, evaluation_preset
from gridcrew_application.evaluation_dataset_inputs import case_input_for_dataset
from gridcrew_application.evaluation_request_inputs import synthetic_request_manifest
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.evaluation_datasets import (
    EvaluationDatasetSnapshot,
    VerifiedEvaluationFixture,
)
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.evaluation_request_inputs import _verify_registered_input
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession, create_async_engine

from tests.integration.test_m3_fragment_context_suite_constraints import (
    _insert_suite,
    _suite_statement_scope,
    _use_0077_guard,
    _use_0089_guard,
)
from tests.integration.test_m3_registry_api import Context
from tests.integration.test_m3_registry_api import context as context
from tests.integration.test_m3_registry_migrations import M3_HEAD, migrate, owned_url
from tests.integration.test_m3_runtime_policy_api import policy_context as policy_context

pytestmark = pytest.mark.integration
HELPER = import_module("migrations.versions.0062_m3_estimated_decision_graph")
LEGACY = import_module("migrations.versions.0036_m3_evaluation_case_tasks")


def migration() -> Any:
    # Keep collection offline while the independently owned migration is being prepared.
    return import_module("migrations.versions.0077_m3_explicit_case_requests")


def dataset_body(
    ctx: Context, identity: UUID, *, schema: Literal[1, 2], version: int
) -> dict[str, Any]:
    snapshot = EvaluationDatasetSnapshot(
        schema_version=schema,
        dataset_id=identity,
        tenant_id=ctx.ids["tenant"],
        organization_id=ctx.ids["organization"],
        workspace_id=ctx.ids["workspace"],
        version=version,
        preset_checksum=PRESET_CHECKSUM,
        request_manifest=synthetic_request_manifest() if schema == 2 else None,
        fixtures=tuple(
            VerifiedEvaluationFixture(
                fixture_key=f.fixture_key,
                source_version=f.version,
                source_registration_id=uuid4(),
                artifact=PayloadReference(
                    artifact_id=uuid4(), artifact_version=1, checksum=f.checksum
                ),
                evidence_id=uuid4(),
                source_read_id=uuid4(),
                checksum=f.checksum,
                size_bytes=f.byte_length,
                media_type=f.media_type,
                data_time=datetime.now(UTC),
            )
            for f in evaluation_preset().fixtures
        ),
    )
    return snapshot.model_dump(mode="json")


async def insert_version(
    connection: AsyncConnection, params: dict[str, Any], body: dict[str, Any]
) -> None:
    await connection.execute(
        text(
            "INSERT INTO dataset_versions (tenant_id,dataset_id,version,snapshot,checksum,"
            "created_by,created_at) "
            "VALUES (:tenant,:dataset,:version,CAST(:body AS jsonb),:sha,:owner,now())"
        ),
        {
            **params,
            "version": body["version"],
            "body": json.dumps(body),
            "sha": payload_checksum(body),
        },
    )


@asynccontextmanager
async def dataset_statement_scope(
    ctx: Context, *, schema: Literal[1, 2] = 2, two_versions: bool = False
) -> AsyncIterator[tuple[AsyncConnection, dict[str, Any], dict[str, Any]]]:
    """Only the real BEFORE guard; never commit a fabricated twenty-source graph."""
    identity = uuid4()
    params = {**ctx.ids, "dataset": identity, "key": "0077-" + identity.hex}
    async with ctx.engine.connect() as connection:
        transaction = await connection.begin()
        try:
            await connection.execute(
                text(
                    "INSERT INTO evaluation_datasets (id,tenant_id,organization_id,"
                    "workspace_id,owner_principal_id,"
                    "business_key,name,status,current_version) VALUES (:dataset,:tenant,"
                    ":organization,:workspace,"
                    ":owner,:key,'0077 metadata guard fixture','active',:current)"
                ),
                {**params, "current": 2 if two_versions else 1},
            )
            if two_versions:
                await insert_version(
                    connection, params, dataset_body(ctx, identity, schema=1, version=1)
                )
            body = dataset_body(ctx, identity, schema=schema, version=2 if two_versions else 1)
            yield connection, params, body
        finally:
            await transaction.rollback()


def input_facts(schema: int, case_id: str) -> dict[str, Any]:
    if schema == 1:
        return cast(dict[str, Any], json.loads(LEGACY.FROZEN_CASES)[case_id])
    return cast(dict[str, Any], migration().FROZEN_V2_INPUTS[case_id])


async def artifact_metadata(
    c: AsyncConnection, ctx: Context, facts: dict[str, Any], *, damage: str | None = None
) -> tuple[UUID, int, str]:
    """Native scoped metadata only; there is deliberately no object-store upload."""
    identity = uuid4()
    params: dict[str, Any] = {
        **ctx.ids,
        "artifact": identity,
        "key": "0077-input-" + identity.hex,
        "checksum": facts["checksum"],
        "size": facts["size_bytes"],
        "media": "application/json",
        "storage": "available",
        "scan": "clean",
        "status": "active",
    }
    if damage == "workspace":
        params["workspace"] = ctx.scopes[3]
    elif damage == "tenant":
        params.update(
            tenant=ctx.other["tenant"], workspace=ctx.other["workspace"], owner=ctx.other["owner"]
        )
    elif damage == "checksum":
        params["checksum"] = "f" * 64
    elif damage == "size":
        params["size"] += 1
    elif damage == "media":
        params["media"] = "text/plain"
    elif damage == "storage":
        params["storage"] = "failed"
    elif damage == "scan":
        params["scan"] = "blocked"
    elif damage == "disabled":
        params["status"] = "disabled"
    elif damage is not None:
        raise AssertionError("Unknown native metadata mutation")
    # The current-version FK is immediate: its target must exist before the pointer is set.
    await c.execute(
        text(
            "INSERT INTO artifacts (id,tenant_id,workspace_id,business_key,title,status,"
            "current_version,"
            "created_by,updated_by) VALUES (:artifact,:tenant,:workspace,:key,'0077 input "
            "metadata',:status,NULL,:owner,:owner)"
        ),
        params,
    )
    await c.execute(
        text(
            "INSERT INTO artifact_versions (tenant_id,artifact_id,version,object_key,checksum,"
            "size_bytes,media_type,"
            "storage_status,scan_status,created_by,created_at) VALUES (:tenant,:artifact,1,"
            ":key,:checksum,:size,"
            ":media,:storage,:scan,:owner,now())"
        ),
        params,
    )
    await c.execute(
        text("UPDATE artifacts SET current_version=1 WHERE tenant_id=:tenant AND id=:artifact"),
        params,
    )
    return identity, 1, params["checksum"]


async def insert_case(
    c: AsyncConnection,
    params: dict[str, Any],
    reference: tuple[UUID, int, str],
    *,
    case_id: str = "file_verify-N04",
    version: int = 1,
    damage: str | None = None,
) -> None:
    values = {
        **params,
        "case": case_id,
        "dataset_version": version,
        "artifact": reference[0],
        "artifact_version": reference[1],
        "checksum": reference[2],
        "preset": PRESET_CHECKSUM,
    }
    if damage == "preset":
        values["preset"] = "f" * 64
    elif damage == "artifact_version":
        values["artifact_version"] = 2
    elif damage == "dataset_version":
        values["dataset_version"] = version + 1
    elif damage == "case":
        values["case"] = "file_verify-N03"
    elif damage is not None:
        raise AssertionError("Unknown native case mutation")
    await c.execute(
        text(
            "INSERT INTO evaluation_case_inputs (tenant_id,dataset_id,dataset_version,case_id,"
            "artifact_id,artifact_version,"
            "checksum,preset_checksum,created_by,created_at) VALUES (:tenant,:dataset,"
            ":dataset_version,:case,"
            ":artifact,:artifact_version,:checksum,:preset,:owner,now())"
        ),
        values,
    )


@pytest.mark.parametrize("schema", [1, 2])
async def test_legacy_and_explicit_dataset_statement_guards_accept_only_their_own_shape(
    context: Context, schema: Literal[1, 2]
) -> None:
    async with dataset_statement_scope(context, schema=schema) as (c, p, body):
        await insert_version(c, p, body)
        stored = await c.scalar(
            text(
                "SELECT snapshot FROM dataset_versions WHERE tenant_id=:tenant AND "
                "dataset_id=:dataset"
            ),
            p,
        )
        assert stored == body
        # This explicit negative separates admission from a complete twenty-source proof.
        with pytest.raises(DBAPIError, match="all twenty") as error:
            async with c.begin_nested():
                await c.execute(text("SET CONSTRAINTS trg_dataset_count_guard IMMEDIATE"))
        assert getattr(error.value.orig, "sqlstate", None) == "23514"


@pytest.mark.parametrize(
    "damage",
    [
        "schema_relabel",
        "legacy_manifest",
        "unknown_schema",
        "manifest_hash",
        "answer",
        "missing_case",
        "wrong_case",
        "source_not_in_dataset",
        "source_version",
        "source_checksum",
        "cross_org",
        "cross_workspace",
    ],
)
async def test_dataset_v2_manifest_or_scope_tampering_is_rejected_at_insert(
    context: Context, damage: str
) -> None:
    async with dataset_statement_scope(context) as (c, p, original):
        body = deepcopy(original)
        if damage == "schema_relabel":
            body["schema_version"] = 1
        elif damage == "legacy_manifest":
            body["schema_version"] = 1
            body["request_manifest"] = {"claims": "client-supplied"}
        elif damage == "unknown_schema":
            body["schema_version"] = 3
        elif damage == "manifest_hash":
            body["request_manifest"]["preset_checksum"] = "f" * 64
        elif damage == "answer":
            body["request_manifest"]["cases"][0]["expected_facts"] = {"record_count": 1}
        elif damage == "missing_case":
            body["request_manifest"]["cases"].pop()
        elif damage == "wrong_case":
            body["request_manifest"]["cases"][0]["case_id"] = body["request_manifest"]["cases"][1][
                "case_id"
            ]
        elif damage.startswith("source_"):
            requested = next(
                case["requests"][0]["source"]
                for case in body["request_manifest"]["cases"]
                if case["requests"]
            )
            fixture = next(
                f
                for f in body["fixtures"]
                if (f["fixture_key"], f["source_version"])
                == (requested["fixture_key"], requested["version"])
            )
            field, value = {
                "source_not_in_dataset": ("fixture_key", "outside.dataset"),
                "source_version": ("source_version", fixture["source_version"] + 1),
                "source_checksum": ("checksum", "f" * 64),
            }[damage]
            fixture[field] = value
        elif damage == "cross_org":
            body["organization_id"] = str(context.scopes[1])
        else:
            body["workspace_id"] = str(context.scopes[3])
        with pytest.raises(DBAPIError) as error:
            async with c.begin_nested():
                await insert_version(c, p, body)
        assert getattr(error.value.orig, "sqlstate", None) == "23514"


@pytest.mark.parametrize(
    "schema,goal_schema,accepted", [(1, 1, True), (2, 2, True), (2, 1, False), (1, 2, False)]
)
async def test_case_input_uses_the_actual_dataset_schema_not_global_relabeling(
    context: Context, schema: Literal[1, 2], goal_schema: int, accepted: bool
) -> None:
    async with dataset_statement_scope(context, schema=schema) as (c, p, body):
        await insert_version(c, p, body)
        reference = await artifact_metadata(c, context, input_facts(goal_schema, "file_verify-N04"))
        if accepted:
            await insert_case(c, p, reference)
            assert (
                await c.scalar(
                    text(
                        "SELECT count(*) FROM evaluation_case_inputs WHERE tenant_id=:tenant "
                        "AND dataset_id=:dataset"
                    ),
                    p,
                )
                == 1
            )
        else:
            with pytest.raises(DBAPIError) as error:
                async with c.begin_nested():
                    await insert_case(c, p, reference)
            assert getattr(error.value.orig, "sqlstate", None) == "23514"


@pytest.mark.parametrize(
    "version,goal_schema,accepted", [(1, 1, True), (2, 2, True), (1, 2, False), (2, 1, False)]
)
async def test_case_input_chooses_the_pinned_dataset_version_even_when_parent_is_v2(
    context: Context, version: int, goal_schema: int, accepted: bool
) -> None:
    async with dataset_statement_scope(context, two_versions=True) as (c, p, body):
        await insert_version(c, p, body)
        reference = await artifact_metadata(c, context, input_facts(goal_schema, "file_verify-N04"))
        if accepted:
            await insert_case(c, p, reference, version=version)
        else:
            with pytest.raises(DBAPIError) as error:
                async with c.begin_nested():
                    await insert_case(c, p, reference, version=version)
            assert getattr(error.value.orig, "sqlstate", None) == "23514"


@pytest.mark.parametrize(
    "damage", ["workspace", "tenant", "checksum", "size", "media", "storage", "scan", "disabled"]
)
async def test_v2_case_input_keeps_all_scoped_artifact_metadata_guards(
    context: Context, damage: str
) -> None:
    async with dataset_statement_scope(context) as (c, p, body):
        await insert_version(c, p, body)
        reference = await artifact_metadata(
            c, context, input_facts(2, "file_verify-N04"), damage=damage
        )
        with pytest.raises(DBAPIError) as error:
            async with c.begin_nested():
                await insert_case(c, p, reference)
        assert getattr(error.value.orig, "sqlstate", None) == "23514"


async def test_registered_request_reads_its_pinned_artifact_after_a_new_version(
    context: Context,
) -> None:
    case = next(c for c in evaluation_preset().cases if c.case_id == "file_verify-N04")
    async with dataset_statement_scope(context) as (connection, params, body):
        await insert_version(connection, params, body)
        dataset = EvaluationDatasetSnapshot.model_validate(body)
        approved = case_input_for_dataset(dataset, payload_checksum(body), case)
        identity, version, checksum = await artifact_metadata(
            connection, context, input_facts(2, case.case_id)
        )
        await insert_case(connection, params, (identity, version, checksum), case_id=case.case_id)
        await connection.execute(
            text(
                "INSERT INTO artifact_versions (tenant_id,artifact_id,version,object_key,checksum,"
                "size_bytes,media_type,storage_status,scan_status,created_by,created_at) "
                "SELECT tenant_id,artifact_id,2,object_key||'.v2',checksum,size_bytes,media_type,"
                "storage_status,scan_status,created_by,created_at FROM artifact_versions "
                "WHERE tenant_id=:tenant AND artifact_id=:id AND version=1"
            ),
            {"tenant": dataset.tenant_id, "id": identity},
        )
        await connection.execute(
            text("UPDATE artifacts SET current_version=2 WHERE tenant_id=:tenant AND id=:id"),
            {"tenant": dataset.tenant_id, "id": identity},
        )
        ref = PayloadReference(artifact_id=identity, artifact_version=version, checksum=checksum)
        later_ref = ref.model_copy(update={"artifact_version": 2})
        async with AsyncSession(bind=connection) as session:
            for historical in (False, True):
                await _verify_registered_input(
                    session, dataset, case.case_id, ref, approved, historical=historical
                )
                with pytest.raises(InvalidMutation, match="registered immutable Artifact"):
                    await _verify_registered_input(
                        session, dataset, case.case_id, later_ref, approved, historical=historical
                    )


@pytest.mark.parametrize("damage", ["preset", "artifact_version", "dataset_version", "case"])
async def test_v2_case_input_cannot_change_its_preset_case_or_version(
    context: Context, damage: str
) -> None:
    async with dataset_statement_scope(context) as (c, p, body):
        await insert_version(c, p, body)
        reference = await artifact_metadata(c, context, input_facts(2, "file_verify-N04"))
        with pytest.raises(DBAPIError) as error:
            async with c.begin_nested():
                await insert_case(c, p, reference, damage=damage)
        assert getattr(error.value.orig, "sqlstate", None) == "23514"


@pytest.mark.parametrize(
    "code,usage,accepted",
    [("new", True, True), ("old", True, True), ("new", False, False), ("unknown", True, False)],
)
async def test_new_suite_pin_is_exact_and_retains_the_old_pin(
    policy_context: Context, code: str, usage: bool, accepted: bool
) -> None:
    m = migration()
    selected = {"new": m.NEW_CODE, "old": m.OLD_CODE, "unknown": "f" * 64}[code]
    async with _suite_statement_scope(policy_context, usage_based=usage, code=selected) as (c, p):
        if accepted:
            await _insert_suite(c, p)
        else:
            with pytest.raises(DBAPIError) as error:
                async with c.begin_nested():
                    await _insert_suite(c, p)
            assert getattr(error.value.orig, "sqlstate", None) == "23514"


@pytest.mark.parametrize(
    "damage",
    [
        "rounds",
        "routing",
        "hard_gate",
        "invalid_output",
        "decision_latency",
        "normal_latency",
        "automatic_cap",
        "budget",
    ],
)
async def test_new_suite_pin_does_not_relax_existing_thresholds(
    policy_context: Context, damage: str
) -> None:
    async with _suite_statement_scope(
        policy_context, usage_based=True, code=migration().NEW_CODE, damage=damage
    ) as (c, p):
        with pytest.raises(DBAPIError) as error:
            async with c.begin_nested():
                await _insert_suite(c, p)
        assert getattr(error.value.orig, "sqlstate", None) == "23514"


async def function_catalog(c: AsyncConnection) -> tuple[list[Any], list[Any]]:
    names = list(migration().FUNCTIONS)
    rows = (
        await c.execute(
            text(
                "SELECT proname,oid::bigint,proowner::bigint,prolang::bigint,prosecdef,"
                "proleakproof,"
                "provolatile,proparallel,proconfig,proacl::text,prosrc FROM pg_proc WHERE "
                "pronamespace='public'::regnamespace "
                "AND proname=ANY(CAST(:names AS text[])) ORDER BY proname"
            ),
            {"names": names},
        )
    ).all()
    triggers = (
        await c.execute(
            text(
                "SELECT oid,tgname,tgfoid,tgtype,tgenabled,tgdeferrable,tginitdeferred FROM "
                "pg_trigger "
                "WHERE tgfoid IN (SELECT oid FROM pg_proc WHERE "
                "pronamespace='public'::regnamespace "
                "AND proname=ANY(CAST(:names AS text[]))) ORDER BY oid"
            ),
            {"names": names},
        )
    ).all()
    assert len(rows) == len(triggers) == 3
    return list(rows), list(triggers)


async def test_three_function_replacements_keep_oid_owner_acl_and_all_trigger_properties() -> None:
    m, url = migration(), owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as c:
            head_catalog, head_triggers = await function_catalog(c)
            business = import_module("migrations.versions.0089_m3_business_request_manifest")
            for name in m.FUNCTIONS[:2]:
                await _use_0089_guard(c, name)
                current, current_triggers = await function_catalog(c)
                assert current_triggers == head_triggers
                row = next(r for r in current if r.proname == name)
                head_row = next(r for r in head_catalog if r.proname == name)
                assert row[:-1] == head_row[:-1]
                assert row.prosrc == business.updated_body(name)
                assert business.original_body(name) == m.updated_body(name)
                await c.exec_driver_sql(
                    HELPER.replacement_sql(name, row.prosrc, business.original_body(name))
                )
            await _use_0077_guard(c)
            original, triggers = await function_catalog(c)
            for name in m.FUNCTIONS:
                row = next(r for r in original if r.proname == name)
                assert row.prosrc == m.updated_body(name)
                with pytest.raises(DBAPIError, match="Unexpected original"):
                    async with c.begin_nested():
                        await c.exec_driver_sql(
                            HELPER.replacement_sql(
                                name, m.original_body(name), m.updated_body(name)
                            )
                        )
                assert await function_catalog(c) == (original, triggers)
                await c.exec_driver_sql(
                    HELPER.replacement_sql(name, m.updated_body(name), m.original_body(name))
                )
                reverted, current_triggers = await function_catalog(c)
                actual = next(r for r in reverted if r.proname == name)
                assert actual[:-1] == row[:-1] and actual.prosrc == m.original_body(name)
                assert current_triggers == triggers
                await c.exec_driver_sql(
                    HELPER.replacement_sql(name, m.original_body(name), m.updated_body(name))
                )
                assert await function_catalog(c) == (original, triggers)
            await c.rollback()
            assert await function_catalog(c) == (head_catalog, head_triggers)
    finally:
        await engine.dispose()


@pytest.mark.parametrize("history", ["dataset_v2", "new_suite"])
async def test_each_new_history_type_blocks_downgrade_before_functions_can_change(
    policy_context: Context, history: str
) -> None:
    m = migration()

    async def reject_without_ddl(c: AsyncConnection) -> None:
        before = await function_catalog(c)
        with pytest.raises(DBAPIError) as error:
            async with c.begin_nested():
                await c.exec_driver_sql(m.DOWNGRADE_GUARD)
        assert getattr(error.value.orig, "sqlstate", None) == "23514"
        assert await function_catalog(c) == before

    if history == "dataset_v2":
        async with dataset_statement_scope(policy_context) as (c, p, body):
            await insert_version(c, p, body)
            await reject_without_ddl(c)
    else:
        async with _suite_statement_scope(policy_context, usage_based=True, code=m.NEW_CODE) as (
            c,
            p,
        ):
            await _insert_suite(c, p)
            await reject_without_ddl(c)


def test_downgrade_emits_history_guard_before_any_replacement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    m = migration()
    statements: list[str] = []

    def blocked(statement: str) -> None:
        statements.append(statement)
        raise RuntimeError("Explicit offline pre-DDL history-block double")

    # 0077 delegates DDL to the shared helper; intercept the actual execution boundary.
    monkeypatch.setattr(HELPER, "_execute", blocked)
    with pytest.raises(RuntimeError, match="pre-DDL"):
        m.downgrade()
    assert statements == [m.DOWNGRADE_GUARD]


def test_frozen_v2_table_matches_all_sixty_authoritative_formatted_requests() -> None:
    m = migration()
    # The migration's independent literal table must agree with the formatter, not runtime mutation.
    assert json.loads(m.MANIFEST_JSON) == synthetic_request_manifest().model_dump(mode="json")
    ctx = cast(
        Context,
        SimpleNamespace(ids={"tenant": uuid4(), "organization": uuid4(), "workspace": uuid4()}),
    )
    snapshot = EvaluationDatasetSnapshot.model_validate(
        dataset_body(ctx, uuid4(), schema=2, version=1)
    )
    checksum = payload_checksum(snapshot.model_dump(mode="json"))
    actual = {
        case.case_id: {"checksum": approved.checksum, "size_bytes": len(approved.content)}
        for case in evaluation_preset().cases
        for approved in [case_input_for_dataset(snapshot, checksum, case)]
    }
    assert actual == m.FROZEN_V2_INPUTS and len(actual) == 60
