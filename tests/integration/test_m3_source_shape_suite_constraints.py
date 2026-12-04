"""Actual 0071 native pin/threshold/history/DDL guards in rolled-back PostgreSQL fixtures."""

import asyncio
from importlib import import_module

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

from tests.integration.test_m3_fragment_context_suite_constraints import (
    EARLIEST_USAGE_CODE,
    LEGACY_CODE,
    _insert_suite,
    _suite_statement_scope,
    _use_0074_guard,
)
from tests.integration.test_m3_registry_api import Context
from tests.integration.test_m3_registry_api import context as context
from tests.integration.test_m3_registry_migrations import M3_HEAD, migrate, owned_url
from tests.integration.test_m3_runtime_policy_api import policy_context as policy_context

pytestmark = pytest.mark.integration
MIGRATION = import_module("migrations.versions.0071_m3_source_shape_suite")
HELPER = import_module("migrations.versions.0062_m3_estimated_decision_graph")


@pytest.mark.parametrize(
    "usage_based,code,accepted",
    [
        (True, MIGRATION.NEW_CODE, True),
        (False, MIGRATION.NEW_CODE, False),
        (True, MIGRATION.OLD_CODE, True),
        (True, EARLIEST_USAGE_CODE, True),
        (True, "1fc9bbfeff0b886178d171fe5b4266973e127b18e1f0ffeb6610b5c42156d3dc", True),
        (True, "b7d77409922ca36472acf7907f6c173e7d1c8f982514b8eadba9fbc6b855fe12", True),
        (False, LEGACY_CODE, True),
        (True, "f" * 64, False),
        (True, MIGRATION.NEW_CODE[:-1] + "0", False),
    ],
)
async def test_new_source_requires_the_exact_usage_model_and_preserves_all_historical_pins(
    policy_context: Context,
    usage_based: bool,
    code: str,
    accepted: bool,
) -> None:
    async with _suite_statement_scope(policy_context, usage_based=usage_based, code=code) as (c, p):
        if accepted:
            await _insert_suite(c, p)
        else:
            with pytest.raises(DBAPIError, match="suite identity, rules or exact policy/dataset"):
                async with c.begin_nested():
                    await _insert_suite(c, p)


@pytest.mark.parametrize(
    "damage",
    [
        "case_count",
        "rounds",
        "routing",
        "hard_gate",
        "invalid_output",
        "decision_latency",
        "normal_latency",
        "automatic_cap",
        "budget",
        "expectations",
        "missing_code",
        "missing_profile",
        "model",
        "dataset",
    ],
)
async def test_shape_pin_does_not_relax_any_rule_or_parent(
    policy_context: Context,
    damage: str,
) -> None:
    async with _suite_statement_scope(
        policy_context,
        usage_based=True,
        code=MIGRATION.NEW_CODE,
        damage=damage,
    ) as (c, p):
        with pytest.raises(DBAPIError, match="suite identity, rules or exact policy/dataset"):
            async with c.begin_nested():
                await _insert_suite(c, p)


async def test_new_suite_history_blocks_downgrade_and_stays_immutable(
    policy_context: Context,
) -> None:
    async with _suite_statement_scope(
        policy_context,
        usage_based=True,
        code=MIGRATION.NEW_CODE,
    ) as (c, p):
        await _insert_suite(c, p)
        query = text(
            "SELECT to_jsonb(v) FROM suite_versions v WHERE tenant_id=:tenant AND suite_id=:suite"
        )
        original = await c.scalar(query, p)
        for statement in (
            MIGRATION.DOWNGRADE_GUARD,
            "DELETE FROM suite_versions WHERE tenant_id=:tenant AND suite_id=:suite",
            "UPDATE suite_versions SET checksum=repeat('f',64) "
            "WHERE tenant_id=:tenant AND suite_id=:suite",
        ):
            with pytest.raises(DBAPIError) as rejected:
                async with c.begin_nested():
                    if statement == MIGRATION.DOWNGRADE_GUARD:
                        await c.exec_driver_sql(statement)
                    else:
                        await c.execute(text(statement), p)
            assert getattr(rejected.value.orig, "sqlstate", None) == "23514"
            assert await c.scalar(query, p) == original


async def test_0071_replacements_preserve_function_owner_acl_oid_and_trigger_identity() -> None:
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as c:
            catalog = text(
                "SELECT oid::bigint,proowner::bigint,prolang::bigint,prosecdef,proleakproof,"
                "provolatile,proparallel,proconfig,proacl::text,prosrc FROM pg_proc "
                "WHERE oid='public.gridcrew_suite_version_guard()'::regprocedure"
            )
            trigger = text(
                "SELECT oid,tgname,tgfoid,tgtype,tgenabled,tgdeferrable,tginitdeferred "
                "FROM pg_trigger WHERE "
                "tgfoid='public.gridcrew_suite_version_guard()'::regprocedure ORDER BY oid"
            )
            current_head_original = (await c.execute(catalog)).one()
            await _use_0074_guard(c)
            head = import_module("migrations.versions.0074_m3_typed_structure_suite")
            observer = import_module("migrations.versions.0072_m3_observer_source_suite")
            head_original = (await c.execute(catalog)).one()
            assert head_original.prosrc == head.updated_body()
            assert head.original_body() == observer.updated_body()
            assert observer.original_body() == MIGRATION.updated_body()
            await c.exec_driver_sql(
                HELPER.replacement_sql(head.FUNCTION, head.updated_body(), head.original_body())
            )
            await c.exec_driver_sql(
                HELPER.replacement_sql(
                    observer.FUNCTION, observer.updated_body(), observer.original_body()
                )
            )
            original = (await c.execute(catalog)).one()
            assert original[:-1] == head_original[:-1]
            original_triggers = (await c.execute(trigger)).all()
            assert original.prosrc == MIGRATION.updated_body() and len(original_triggers) == 1
            old, new = MIGRATION.original_body(), MIGRATION.updated_body()
            with pytest.raises(DBAPIError, match="Unexpected original"):
                async with c.begin_nested():
                    await c.exec_driver_sql(HELPER.replacement_sql(MIGRATION.FUNCTION, old, new))
            assert (await c.execute(catalog)).one() == original
            await c.exec_driver_sql(HELPER.replacement_sql(MIGRATION.FUNCTION, new, old))
            reverted = (await c.execute(catalog)).one()
            assert reverted[:-1] == original[:-1] and reverted.prosrc == old
            assert (await c.execute(trigger)).all() == original_triggers
            await c.exec_driver_sql(HELPER.replacement_sql(MIGRATION.FUNCTION, old, new))
            assert (await c.execute(catalog)).one() == original
            assert (await c.execute(trigger)).all() == original_triggers
            await c.rollback()
            assert (await c.execute(catalog)).one() == current_head_original
    finally:
        await engine.dispose()
