"""Native current-source Suite admission; these SQL vectors do not run models."""

from importlib import import_module

import pytest
from sqlalchemy.exc import DBAPIError

from tests.integration.test_m3_explicit_case_request_constraints import function_catalog
from tests.integration.test_m3_fragment_context_suite_constraints import (
    _insert_suite,
    _suite_statement_scope,
)
from tests.integration.test_m3_registry_api import Context
from tests.integration.test_m3_registry_api import context as context
from tests.integration.test_m3_runtime_policy_api import policy_context as policy_context

pytestmark = pytest.mark.integration
MIGRATION = import_module("migrations.versions.0085_m3_sandbox_task")
HELPER = import_module("migrations.versions.0062_m3_estimated_decision_graph")


@pytest.mark.parametrize("source", ["current", "previous"])
async def test_sandbox_current_and_historical_scoring_sources_remain_admitted(
    policy_context: Context, source: str
) -> None:
    code = MIGRATION.NEW_CODE if source == "current" else MIGRATION.OLD_CODE
    async with _suite_statement_scope(policy_context, usage_based=True, code=code) as (c, p):
        await _insert_suite(c, p)


async def test_sandbox_suite_source_does_not_admit_an_unknown_scorer(
    policy_context: Context,
) -> None:
    async with _suite_statement_scope(policy_context, usage_based=True, code="f" * 64) as (c, p):
        with pytest.raises(DBAPIError) as error:
            async with c.begin_nested():
                await _insert_suite(c, p)
        assert getattr(error.value.orig, "sqlstate", None) == "23514"


async def test_current_suite_history_blocks_source_removal_without_mutating_functions(
    policy_context: Context,
) -> None:
    async with _suite_statement_scope(
        policy_context, usage_based=True, code=MIGRATION.NEW_CODE
    ) as (c, p):
        await _insert_suite(c, p)
        before = await function_catalog(c)
        with pytest.raises(DBAPIError) as error:
            async with c.begin_nested():
                await c.exec_driver_sql(MIGRATION.SUITE_DOWNGRADE_GUARD)
                await c.exec_driver_sql(
                    HELPER.replacement_sql(
                        MIGRATION.FUNCTION, MIGRATION.updated_body(), MIGRATION.original_body()
                    )
                )
        assert getattr(error.value.orig, "sqlstate", None) == "23514"
        assert await function_catalog(c) == before
