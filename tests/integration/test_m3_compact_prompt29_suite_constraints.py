"""Exact PostgreSQL scorer adoption retains old Suites and original gates."""

import json
from importlib import import_module

import pytest
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy.exc import DBAPIError

from tests.integration.test_m3_fragment_context_suite_constraints import _insert_suite
from tests.integration.test_m3_ordered_context_suite_constraints import v3_suite_scope
from tests.integration.test_m3_privacy_witness_suite_constraints import _catalog, _stored_suite
from tests.integration.test_m3_registry_api import Context
from tests.integration.test_m3_registry_api import context as context
from tests.integration.test_m3_runtime_policy_api import policy_context as policy_context

pytestmark = pytest.mark.integration
M = import_module("migrations.versions.0113_m3_compact_prompt29")
HELPER = import_module("migrations.versions.0062_m3_estimated_decision_graph")


@pytest.mark.parametrize("code", [M.OLD_CODE, M.NEW_CODE])
async def test_original_and_new_exact_sources_are_admitted(
    policy_context: Context,
    code: str,
) -> None:
    async with v3_suite_scope(policy_context, code, current_guard=True) as (c, p):
        await _insert_suite(c, p)
        assert await _stored_suite(c, p) is not None


@pytest.mark.parametrize(
    "damage", ["rounds", "hard_gate", "invalid_output", "normal_latency", "model"]
)
async def test_source_adoption_does_not_change_any_original_gate(
    policy_context: Context,
    damage: str,
) -> None:
    async with v3_suite_scope(policy_context, M.NEW_CODE, damage, current_guard=True) as (c, p):
        with pytest.raises(DBAPIError) as rejected:
            async with c.begin_nested():
                await _insert_suite(c, p)
        assert getattr(rejected.value.orig, "sqlstate", None) == "23514"


@pytest.mark.parametrize("code", [None, "f" * 64])
async def test_unfrozen_source_is_rejected_without_metadata_change(
    policy_context: Context,
    code: str | None,
) -> None:
    async with v3_suite_scope(policy_context, M.NEW_CODE, current_guard=True) as (c, p):
        suite = json.loads(p["suite_body"])
        suite["rules"]["scoring_code_checksum"] = code
        p.update(suite_body=json.dumps(suite), suite_sha=payload_checksum(suite))
        before = await _catalog(c)
        with pytest.raises(DBAPIError) as rejected:
            async with c.begin_nested():
                await _insert_suite(c, p)
        assert getattr(rejected.value.orig, "sqlstate", None) == "23514"
        assert await _catalog(c) == before


async def test_exact_roundtrip_preserves_old_suite_oids_acls_and_all_other_guards(
    policy_context: Context,
) -> None:
    async with v3_suite_scope(policy_context, M.OLD_CODE, current_guard=True) as (c, p):
        from tests.integration.test_m3_fragment_context_suite_constraints import _use_0113_guard

        await _use_0113_guard(c, M.FUNCTION)
        await _insert_suite(c, p)
        before, stored = await _catalog(c), await _stored_suite(c, p)
        await c.exec_driver_sql(M.unchanged_guards_sql())
        await c.exec_driver_sql(
            HELPER.replacement_sql(M.FUNCTION, M.updated_body(), M.original_body())
        )
        assert await _stored_suite(c, p) == stored
        reverted = await _catalog(c)
        assert [row[:-1] for row in reverted[0]] == [row[:-1] for row in before[0]]
        assert reverted[1:] == before[1:]
        await c.exec_driver_sql(
            HELPER.replacement_sql(M.FUNCTION, M.original_body(), M.updated_body())
        )
        assert await _catalog(c) == before


async def test_new_suite_history_prevents_downgrade_and_mutation(policy_context: Context) -> None:
    async with v3_suite_scope(policy_context, M.NEW_CODE, current_guard=True) as (c, p):
        await _insert_suite(c, p)
        before = await _stored_suite(c, p)
        with pytest.raises(DBAPIError) as rejected:
            async with c.begin_nested():
                await c.exec_driver_sql(M.DOWNGRADE_GUARD)
        assert getattr(rejected.value.orig, "sqlstate", None) == "23514"
        assert await _stored_suite(c, p) == before
