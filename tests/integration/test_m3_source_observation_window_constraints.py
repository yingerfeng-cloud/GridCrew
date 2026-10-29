"""Native 0083 metadata guards; collection alone does not prove database execution."""

import asyncio
from importlib import import_module

import pytest
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

from tests.integration.test_m3_explicit_case_request_constraints import function_catalog
from tests.integration.test_m3_fragment_context_suite_constraints import (
    _insert_suite,
    _suite_statement_scope,
    _use_0083_guard,
)
from tests.integration.test_m3_registry_api import Context
from tests.integration.test_m3_registry_api import context as context
from tests.integration.test_m3_registry_migrations import M3_HEAD, migrate, owned_url
from tests.integration.test_m3_runtime_policy_api import policy_context as policy_context

pytestmark = pytest.mark.integration
MIGRATION = import_module("migrations.versions.0083_m3_observation_window")
PREVIOUS = import_module("migrations.versions.0082_m3_document_fact_prompt")
HELPER = import_module("migrations.versions.0062_m3_estimated_decision_graph")


@pytest.mark.parametrize("code", [MIGRATION.NEW_CODE, PREVIOUS.NEW_CODE, PREVIOUS.OLD_CODE])
async def test_current_observation_window_and_both_prior_scoring_sources_remain_accepted(
    policy_context: Context, code: str
) -> None:
    async with _suite_statement_scope(policy_context, usage_based=True, code=code) as (c, p):
        await _insert_suite(c, p)


@pytest.mark.parametrize(("usage_based", "code"), [(True, "f" * 64), (False, MIGRATION.NEW_CODE)])
async def test_unknown_or_wrong_profile_source_remains_rejected(
    policy_context: Context, usage_based: bool, code: str
) -> None:
    async with _suite_statement_scope(policy_context, usage_based=usage_based, code=code) as (c, p):
        with pytest.raises(DBAPIError) as error:
            async with c.begin_nested():
                await _insert_suite(c, p)
        assert getattr(error.value.orig, "sqlstate", None) == "23514"


async def test_new_observation_window_history_blocks_downgrade_before_function_changes(
    policy_context: Context,
) -> None:
    async with _suite_statement_scope(
        policy_context, usage_based=True, code=MIGRATION.NEW_CODE
    ) as (c, p):
        await _insert_suite(c, p)
        before = await function_catalog(c)
        with pytest.raises(DBAPIError) as error:
            async with c.begin_nested():
                await c.exec_driver_sql(MIGRATION.DOWNGRADE_GUARD)
        assert getattr(error.value.orig, "sqlstate", None) == "23514"
        assert await function_catalog(c) == before


async def test_source_observation_window_roundtrip_keeps_oids_owners_acls_triggers_and_bodies() -> (
    None
):
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as c:
            current_head = await function_catalog(c)
            await _use_0083_guard(c)
            head = await function_catalog(c)
            await c.exec_driver_sql(
                HELPER.replacement_sql(
                    MIGRATION.FUNCTION, MIGRATION.updated_body(), MIGRATION.original_body()
                )
            )
            prior = await function_catalog(c)
            assert [row[:-1] for row in prior[0]] == [row[:-1] for row in head[0]]
            assert prior[1] == head[1]
            assert next(r for r in prior[0] if r.proname == MIGRATION.FUNCTION).prosrc == (
                MIGRATION.original_body()
            )
            assert [r for r in prior[0] if r.proname != MIGRATION.FUNCTION] == [
                r for r in head[0] if r.proname != MIGRATION.FUNCTION
            ]
            await c.exec_driver_sql(
                HELPER.replacement_sql(
                    MIGRATION.FUNCTION, MIGRATION.original_body(), MIGRATION.updated_body()
                )
            )
            upgraded = await function_catalog(c)
            assert upgraded == head
            assert [row[:-1] for row in upgraded[0]] == [row[:-1] for row in head[0]]
            assert upgraded[1] == head[1]
            assert next(r for r in upgraded[0] if r.proname == MIGRATION.FUNCTION).prosrc == (
                MIGRATION.updated_body()
            )
            assert [r for r in upgraded[0] if r.proname != MIGRATION.FUNCTION] == [
                r for r in head[0] if r.proname != MIGRATION.FUNCTION
            ]
            with pytest.raises(DBAPIError, match="Unexpected original"):
                async with c.begin_nested():
                    await c.exec_driver_sql(
                        HELPER.replacement_sql(
                            MIGRATION.FUNCTION, MIGRATION.original_body(), MIGRATION.updated_body()
                        )
                    )
            assert await function_catalog(c) == upgraded
            await c.rollback()
            assert await function_catalog(c) == current_head
    finally:
        await engine.dispose()
