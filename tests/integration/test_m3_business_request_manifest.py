"""0089 actual PG statement guards and rollback-only migration metadata checks.

Dataset/source and Suite environment fixtures intentionally remain incomplete
deferred graphs. These real public-table INSERTs prove immediate SQL constraints,
not a registered real-source Dataset, formal Task, model execution or M3 score.
"""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from copy import deepcopy
from importlib import import_module
from typing import Any
from uuid import uuid4

import pytest
from gridcrew_application.evaluation_request_inputs import synthetic_request_manifest
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from tests.integration.test_m3_explicit_case_request_constraints import (
    artifact_metadata,
    dataset_body,
    dataset_statement_scope,
    function_catalog,
    input_facts,
    insert_case,
    insert_version,
)
from tests.integration.test_m3_fragment_context_suite_constraints import (
    _insert_suite,
    _suite_statement_scope,
    _use_0089_guard,
)
from tests.integration.test_m3_registry_api import Context
from tests.integration.test_m3_registry_api import context as context
from tests.integration.test_m3_registry_migrations import M3_HEAD, migrate, owned_url
from tests.integration.test_m3_runtime_policy_api import policy_context as policy_context

pytestmark = pytest.mark.integration
HELPER = import_module("migrations.versions.0062_m3_estimated_decision_graph")


def migration() -> Any:
    # No DB or migration action during collection; root owns applying the new head.
    return import_module("migrations.versions.0089_m3_business_request_manifest")


def select_manifest(body: dict[str, Any], profile: int) -> dict[str, Any]:
    body = deepcopy(body)
    if profile == 2:
        body["request_manifest"] = synthetic_request_manifest(version=2).model_dump(mode="json")
    return body


@pytest.mark.parametrize("profile", [0, 1, 2])
async def test_actual_dataset_and_all_sixty_case_inputs_keep_each_immutable_manifest(
    context: Context, profile: int
) -> None:
    async with dataset_statement_scope(context, schema=1 if profile == 0 else 2) as (c, p, body):
        body = select_manifest(body, profile)
        await insert_version(c, p, body)
        stored = await c.scalar(
            text(
                "SELECT snapshot FROM public.dataset_versions WHERE tenant_id=:tenant "
                "AND dataset_id=:dataset AND version=1"
            ),
            p,
        )
        assert stored == body
        size = await c.scalar(
            text(
                "SELECT octet_length(snapshot::text) FROM public.dataset_versions "
                "WHERE tenant_id=:tenant AND dataset_id=:dataset AND version=1"
            ),
            p,
        )
        assert isinstance(size, int) and size <= 32768
        frozen = migration().FROZEN_INPUTS_V2 if profile == 2 else None
        legacy = import_module("migrations.versions.0036_m3_evaluation_case_tasks")
        case_ids = list(json.loads(legacy.FROZEN_CASES))
        assert len(case_ids) == 60
        for case_id in case_ids:
            facts = (
                frozen[case_id]
                if frozen is not None
                else input_facts(1 if profile == 0 else 2, case_id)
            )
            reference = await artifact_metadata(c, context, facts)
            await insert_case(c, p, reference, case_id=case_id)
        assert (
            await c.scalar(
                text(
                    "SELECT count(*) FROM public.evaluation_case_inputs "
                    "WHERE tenant_id=:tenant AND dataset_id=:dataset AND dataset_version=1"
                ),
                p,
            )
            == 60
        )
        with pytest.raises(DBAPIError, match="all twenty") as rejected:
            async with c.begin_nested():
                await c.execute(text("SET CONSTRAINTS trg_dataset_count_guard IMMEDIATE"))
        assert getattr(rejected.value.orig, "sqlstate", None) == "23514"


@pytest.mark.parametrize(
    "damage",
    [
        "goal",
        "answer",
        "missing_case",
        "case_identity",
        "pool_index",
        "duplicate_pool",
        "manifest_checksum",
        "source_version",
        "source_checksum",
        "schema_relabel",
        "tenant",
        "organization",
        "workspace",
    ],
)
async def test_actual_v2_dataset_trigger_rejects_manifest_or_scope_tampering(
    context: Context, damage: str
) -> None:
    async with dataset_statement_scope(context) as (c, p, original):
        body = select_manifest(original, 2)
        manifest = body["request_manifest"]
        case = manifest["cases"][0]
        if damage == "goal":
            case["business_goal"] += "改变后的业务目标"
        elif damage == "answer":
            case["expected_disposition"] = "execute"
        elif damage == "missing_case":
            manifest["cases"].pop()
        elif damage == "case_identity":
            case["case_id"] = manifest["cases"][1]["case_id"]
        elif damage == "pool_index":
            case["request_indices"] = [59]
        elif damage == "duplicate_pool":
            manifest["source_requests"].append(manifest["source_requests"][0])
        elif damage == "manifest_checksum":
            manifest["preset_checksum"] = "f" * 64
        elif damage in {"source_version", "source_checksum"}:
            requested = manifest["source_requests"][0]["source"]
            fixture = next(
                f
                for f in body["fixtures"]
                if (f["fixture_key"], f["source_version"])
                == (requested["fixture_key"], requested["version"])
            )
            fixture["source_version" if damage == "source_version" else "checksum"] = (
                fixture["source_version"] + 1 if damage == "source_version" else "f" * 64
            )
        elif damage == "schema_relabel":
            body["schema_version"] = 1
        elif damage == "tenant":
            body["tenant_id"] = str(context.other["tenant"])
        elif damage == "organization":
            body["organization_id"] = str(context.scopes[1])
        else:
            body["workspace_id"] = str(context.scopes[3])
        with pytest.raises(DBAPIError) as rejected:
            async with c.begin_nested():
                await insert_version(c, p, body)
        assert getattr(rejected.value.orig, "sqlstate", None) == "23514"


@pytest.mark.parametrize(
    "dataset_profile,input_profile,accepted",
    [
        (0, 0, True),
        (1, 1, True),
        (2, 2, True),
        (0, 2, False),
        (1, 2, False),
        (2, 0, False),
        (2, 1, False),
    ],
)
async def test_actual_case_input_trigger_selects_dataset_manifest_not_latest_default(
    context: Context, dataset_profile: int, input_profile: int, accepted: bool
) -> None:
    case_id = "file_verify-N04"
    async with dataset_statement_scope(context, schema=1 if dataset_profile == 0 else 2) as (
        c,
        p,
        original,
    ):
        await insert_version(c, p, select_manifest(original, dataset_profile))
        facts = (
            migration().FROZEN_INPUTS_V2[case_id]
            if input_profile == 2
            else input_facts(1 if input_profile == 0 else 2, case_id)
        )
        reference = await artifact_metadata(c, context, facts)
        if accepted:
            await insert_case(c, p, reference, case_id=case_id)
        else:
            with pytest.raises(DBAPIError) as rejected:
                async with c.begin_nested():
                    await insert_case(c, p, reference, case_id=case_id)
            assert getattr(rejected.value.orig, "sqlstate", None) == "23514"


@pytest.mark.parametrize(
    "damage",
    [
        "tenant",
        "workspace",
        "checksum",
        "size",
        "media",
        "storage",
        "scan",
        "disabled",
        "case",
    ],
)
async def test_new_case_input_keeps_actual_artifact_scope_and_storage_fences(
    context: Context, damage: str
) -> None:
    async with dataset_statement_scope(context) as (c, p, body):
        await insert_version(c, p, select_manifest(body, 2))
        facts = migration().FROZEN_INPUTS_V2["file_verify-N04"]
        reference = await artifact_metadata(
            c, context, facts, damage=None if damage == "case" else damage
        )
        with pytest.raises(DBAPIError) as rejected:
            async with c.begin_nested():
                await insert_case(c, p, reference, damage="case" if damage == "case" else None)
        assert getattr(rejected.value.orig, "sqlstate", None) == "23514"


@asynccontextmanager
async def business_suite_scope(
    ctx: Context, *, profile: int, code: str, damage: str | None = None
) -> AsyncIterator[tuple[AsyncConnection, dict[str, Any]]]:
    """Reuse actual policy/Suite parents; insert a second immutable Dataset, never UPDATE one."""
    async with _suite_statement_scope(ctx, usage_based=True, code=code, damage=damage) as (c, p):
        if profile == 0:
            yield c, p
            return
        identity = uuid4()
        body = select_manifest(dataset_body(ctx, identity, schema=2, version=1), profile)
        params = {**p, "dataset": identity, "key": identity.hex}
        await c.execute(
            text(
                "INSERT INTO evaluation_datasets (id,tenant_id,organization_id,workspace_id,"
                "owner_principal_id,business_key,name,status,current_version) VALUES "
                "(:dataset,:tenant,:org,:workspace,:owner,:key,'0089 statement fixture','active',1)"
            ),
            params,
        )
        await insert_version(c, params, body)
        suite = json.loads(p["suite_body"])
        suite["definition"]["dataset"].update(
            dataset_id=str(identity), version=1, checksum=payload_checksum(body)
        )
        params.update(suite_body=json.dumps(suite), suite_sha=payload_checksum(suite))
        yield c, params


@pytest.mark.parametrize(
    "profile,code,accepted",
    [
        (0, "old", True),
        (0, "new", True),
        (1, "old", True),
        (1, "new", True),
        (2, "old", False),
        (2, "new", True),
        (2, "unknown", False),
    ],
)
async def test_actual_suite_trigger_binds_v2_to_new_code_and_keeps_old_dataset_branches(
    policy_context: Context, profile: int, code: str, accepted: bool
) -> None:
    m = migration()
    selected = {"old": m.SUITE.NEW_CODE, "new": m.NEW_CODE, "unknown": "f" * 64}[code]
    async with business_suite_scope(policy_context, profile=profile, code=selected) as (c, p):
        if accepted:
            await _insert_suite(c, p)
        else:
            with pytest.raises(DBAPIError) as rejected:
                async with c.begin_nested():
                    await _insert_suite(c, p)
            assert getattr(rejected.value.orig, "sqlstate", None) == "23514"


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
        "dataset",
        "model",
    ],
)
async def test_actual_v2_suite_keeps_original_threshold_and_policy_guards(
    policy_context: Context, damage: str
) -> None:
    async with business_suite_scope(
        policy_context,
        profile=2,
        code=migration().NEW_CODE,
        damage=None if damage == "dataset" else damage,
    ) as (c, p):
        if damage == "dataset":
            suite = json.loads(p["suite_body"])
            suite["definition"]["dataset"]["checksum"] = "f" * 64
            p.update(suite_body=json.dumps(suite), suite_sha=payload_checksum(suite))
        with pytest.raises(DBAPIError) as rejected:
            async with c.begin_nested():
                await _insert_suite(c, p)
        assert getattr(rejected.value.orig, "sqlstate", None) == "23514"


async def test_0089_actual_upgrade_bodies_roundtrip_preserve_oid_owner_acl_and_triggers() -> None:
    m, url = migration(), owned_url()
    assert m.revision == "0089_m3_request_manifest_v2" and len(m.revision) <= 32
    assert m.down_revision == "0088_m3_file_v3_result_graph"
    current = import_module("migrations.versions.0097_m3_approval_prompt_suite")
    latest = import_module("migrations.versions.0099_m3_exact_args_suite")
    role_scope = import_module("migrations.versions.0101_m3_role_scope_suite")
    delivery = import_module("migrations.versions.0102_m3_delivery_duty_suite")
    current_head = import_module("migrations.versions.0103_m3_citation_duty_suite")
    model_head = import_module("migrations.versions.0104_m3_terra_none")
    newest = import_module("migrations.versions.0105_m3_bound_input_suite")
    diagnostic = import_module("migrations.versions.0106_m3_calibration_test_costs")
    native_arguments = import_module("migrations.versions.0107_m3_native_argument_suite")
    assert native_arguments.down_revision == diagnostic.revision
    assert diagnostic.down_revision == newest.revision
    assert newest.down_revision == model_head.revision
    assert newest.PREVIOUS is current_head
    assert model_head.down_revision == current_head.revision
    assert current_head.down_revision == delivery.revision
    assert current_head.PREVIOUS is delivery
    assert delivery.PREVIOUS is role_scope
    assert role_scope.down_revision == "0100_m3_commit_query_plans"
    assert role_scope.PREVIOUS is latest
    assert latest.down_revision == "0098_m3_openai_pair"
    assert latest.PREVIOUS is current
    assert len(latest.revision) <= 32
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as c:
            assert await c.scalar(text("SELECT version_num FROM alembic_version")) == M3_HEAD
            head = await function_catalog(c)
            for name in m.FUNCTIONS:
                await _use_0089_guard(c, name)
            selected = await function_catalog(c)
            assert selected[1] == head[1]
            assert [row[:-1] for row in selected[0]] == [row[:-1] for row in head[0]]
            for name in m.FUNCTIONS:
                before, after = m.original_body(name), m.updated_body(name)
                original = next(row for row in selected[0] if row.proname == name)
                assert original.prosrc == after
                with pytest.raises(DBAPIError, match="Unexpected original"):
                    async with c.begin_nested():
                        await c.exec_driver_sql(HELPER.replacement_sql(name, before, after))
                assert await function_catalog(c) == selected
                await c.exec_driver_sql(HELPER.replacement_sql(name, after, before))
                reverted, triggers = await function_catalog(c)
                actual = next(row for row in reverted if row.proname == name)
                assert actual[:-1] == original[:-1] and actual.prosrc == before
                assert triggers == selected[1]
                await c.exec_driver_sql(HELPER.replacement_sql(name, before, after))
                assert await function_catalog(c) == selected
            await c.rollback()
            assert await function_catalog(c) == head
    finally:
        await engine.dispose()


@pytest.mark.parametrize("history", ["manifest_v2", "new_suite"])
async def test_actual_new_history_blocks_0089_downgrade_before_any_replacement(
    policy_context: Context, history: str
) -> None:
    async def reject(c: AsyncConnection) -> None:
        before = await function_catalog(c)
        with pytest.raises(DBAPIError, match="history prevents downgrade") as rejected:
            async with c.begin_nested():
                await c.exec_driver_sql(migration().DOWNGRADE_GUARD)
        assert getattr(rejected.value.orig, "sqlstate", None) == "23514"
        assert await function_catalog(c) == before

    if history == "manifest_v2":
        async with dataset_statement_scope(policy_context) as (c, p, body):
            await insert_version(c, p, select_manifest(body, 2))
            await reject(c)
    else:
        async with business_suite_scope(policy_context, profile=2, code=migration().NEW_CODE) as (
            c,
            p,
        ):
            await _insert_suite(c, p)
            await reject(c)
