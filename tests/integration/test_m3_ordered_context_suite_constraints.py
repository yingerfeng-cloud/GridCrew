"""0092 real SQL Suite gates in rollback fixtures; no model, upload or full score claim."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from importlib import import_module
from typing import Any, Literal
from uuid import uuid4

import pytest
from gridcrew_application.evaluation_request_inputs import synthetic_request_manifest
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from tests.integration.test_m3_explicit_case_request_constraints import (
    dataset_body,
    function_catalog,
    insert_version,
)
from tests.integration.test_m3_fragment_context_suite_constraints import (
    _insert_suite,
    _suite_statement_scope,
)
from tests.integration.test_m3_registry_api import Context
from tests.integration.test_m3_registry_api import context as context
from tests.integration.test_m3_registry_migrations import M3_HEAD, migrate, owned_url
from tests.integration.test_m3_runtime_policy_api import policy_context as policy_context

pytestmark = pytest.mark.integration
MIGRATION = import_module("migrations.versions.0092_m3_ordered_context_suite")
PREVIOUS = import_module("migrations.versions.0091_m3_prior_fault_inputs")
HELPER = import_module("migrations.versions.0062_m3_estimated_decision_graph")


@asynccontextmanager
async def v3_suite_scope(
    ctx: Context,
    code: str,
    damage: str | None = None,
    *,
    current_guard: bool = False,
    request_version: Literal[3, 4] = 3,
) -> AsyncIterator[tuple[AsyncConnection, dict[str, Any]]]:
    # Original deferred source/environment fixtures stay incomplete. Only immediate
    # public statement guards are tested; no trigger/FK/constraint is disabled.
    async with _suite_statement_scope(
        ctx, usage_based=True, code=code, damage=damage, historical_guard=False
    ) as (c, params):
        if not current_guard:
            from tests.integration.test_m3_fragment_context_suite_constraints import _use_0103_guard

            await _use_0103_guard(c)
        identity = uuid4()
        body = dataset_body(ctx, identity, schema=2, version=1)
        body["request_manifest"] = synthetic_request_manifest(version=request_version).model_dump(
            mode="json"
        )
        p = {**params, "dataset": identity, "key": identity.hex}
        await c.execute(
            text(
                "INSERT INTO evaluation_datasets (id,tenant_id,organization_id,workspace_id,"
                "owner_principal_id,business_key,name,status,current_version) VALUES "
                "(:dataset,:tenant,:org,:workspace,:owner,:key,'0092 statement fixture','active',1)"
            ),
            p,
        )
        await insert_version(c, p, body)
        suite = json.loads(p["suite_body"])
        suite["definition"]["dataset"].update(
            dataset_id=str(identity), version=1, checksum=payload_checksum(body)
        )
        p.update(suite_body=json.dumps(suite), suite_sha=payload_checksum(suite))
        yield c, p


@pytest.mark.parametrize("code", [MIGRATION.OLD_CODE, MIGRATION.NEW_CODE])
async def test_exact_v3_manifest_accepts_old_ae09_and_new_ordered_source(
    policy_context: Context, code: str
) -> None:
    async with v3_suite_scope(policy_context, code) as (c, p):
        await _insert_suite(c, p)
        if code == MIGRATION.OLD_CODE:
            # Existing ae09 V3 facts do not prevent reverting only the new allowance.
            await c.exec_driver_sql(MIGRATION.DOWNGRADE_GUARD)


@pytest.mark.parametrize("damage", ["unknown_code", "null_code"])
async def test_unknown_or_null_v3_source_is_rejected_without_metadata_change(
    policy_context: Context, damage: str
) -> None:
    async with v3_suite_scope(policy_context, MIGRATION.NEW_CODE) as (c, p):
        suite = json.loads(p["suite_body"])
        suite["rules"]["scoring_code_checksum"] = None if damage == "null_code" else "f" * 64
        p.update(suite_body=json.dumps(suite), suite_sha=payload_checksum(suite))
        before = await function_catalog(c)
        with pytest.raises(DBAPIError) as rejected:
            async with c.begin_nested():
                await _insert_suite(c, p)
        assert getattr(rejected.value.orig, "sqlstate", None) == "23514"
        assert await function_catalog(c) == before


@pytest.mark.parametrize(
    "damage", ["rounds", "hard_gate", "invalid_output", "normal_latency", "model"]
)
async def test_original_threshold_and_policy_guards_remain_mandatory(
    policy_context: Context, damage: str
) -> None:
    async with v3_suite_scope(policy_context, MIGRATION.NEW_CODE, damage) as (c, p):
        with pytest.raises(DBAPIError) as rejected:
            async with c.begin_nested():
                await _insert_suite(c, p)
        assert getattr(rejected.value.orig, "sqlstate", None) == "23514"


async def test_new_source_suite_history_blocks_downgrade_before_any_function_change(
    policy_context: Context,
) -> None:
    async with v3_suite_scope(policy_context, MIGRATION.NEW_CODE) as (c, p):
        await _insert_suite(c, p)
        before = await function_catalog(c)
        with pytest.raises(DBAPIError) as rejected:
            async with c.begin_nested():
                await c.exec_driver_sql(MIGRATION.DOWNGRADE_GUARD)
                await c.exec_driver_sql(
                    HELPER.replacement_sql(
                        MIGRATION.FUNCTION, MIGRATION.updated_body(), MIGRATION.original_body()
                    )
                )
        assert getattr(rejected.value.orig, "sqlstate", None) == "23514"
        assert await function_catalog(c) == before


async def test_0092_whole_source_roundtrip_keeps_all_oids_owner_acl_and_triggers() -> None:
    from tests.integration.test_m3_fragment_context_suite_constraints import _use_0089_guard

    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as c:
            installed = await function_catalog(c)
            name = MIGRATION.FUNCTION
            await _use_0089_guard(c, name)
            await c.exec_driver_sql(
                HELPER.replacement_sql(
                    name, PREVIOUS.original_body(name), PREVIOUS.updated_body(name)
                )
            )
            old = await function_catalog(c)
            for row in old[0]:
                assert row.prosrc == PREVIOUS.updated_body(row.proname)
            await c.exec_driver_sql(MIGRATION.unchanged_guards_sql())
            upgrade = HELPER.replacement_sql(
                name, MIGRATION.original_body(), MIGRATION.updated_body()
            )
            downgrade = HELPER.replacement_sql(
                name, MIGRATION.updated_body(), MIGRATION.original_body()
            )
            await c.exec_driver_sql(upgrade)
            updated = await function_catalog(c)
            for row in updated[0]:
                assert row.prosrc == (
                    MIGRATION.updated_body()
                    if row.proname == name
                    else PREVIOUS.updated_body(row.proname)
                )
            assert [row[:-1] for row in old[0]] == [row[:-1] for row in updated[0]]
            assert [row[:-1] for row in old[0]] == [row[:-1] for row in installed[0]]
            assert old[1] == updated[1] == installed[1]
            await c.exec_driver_sql(MIGRATION.unchanged_guards_sql())
            await c.exec_driver_sql(MIGRATION.DOWNGRADE_GUARD)
            await c.exec_driver_sql(downgrade)
            assert await function_catalog(c) == old
            await c.exec_driver_sql(upgrade)
            assert await function_catalog(c) == updated
            with pytest.raises(DBAPIError, match="Unexpected original"):
                async with c.begin_nested():
                    await c.exec_driver_sql(upgrade)
            assert await function_catalog(c) == updated
            await c.rollback()
            assert await function_catalog(c) == installed
    finally:
        await engine.dispose()
