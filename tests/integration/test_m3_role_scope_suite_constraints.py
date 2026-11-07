"""Real PostgreSQL source adoption, unchanged gates, and immutable Suite history."""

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
M = import_module("migrations.versions.0101_m3_role_scope_suite")
HELPER = import_module("migrations.versions.0062_m3_estimated_decision_graph")


@pytest.mark.parametrize("code", [M.OLD_CODE, M.NEW_CODE])
async def test_exact_previous_and_role_scope_sources_are_admitted(
    policy_context: Context, code: str
) -> None:
    async with v3_suite_scope(policy_context, code) as (c, p):
        await _insert_suite(c, p)
        assert await _stored_suite(c, p) is not None


@pytest.mark.parametrize("code", [None, "f" * 64])
async def test_unadopted_or_missing_source_is_rejected_without_metadata_change(
    policy_context: Context, code: str | None
) -> None:
    async with v3_suite_scope(policy_context, M.NEW_CODE) as (c, p):
        suite = json.loads(p["suite_body"])
        suite["rules"]["scoring_code_checksum"] = code
        p.update(suite_body=json.dumps(suite), suite_sha=payload_checksum(suite))
        before = await _catalog(c)
        with pytest.raises(DBAPIError) as rejected:
            async with c.begin_nested():
                await _insert_suite(c, p)
        assert getattr(rejected.value.orig, "sqlstate", None) == "23514"
        assert await _catalog(c) == before


@pytest.mark.parametrize(
    "damage", ["rounds", "hard_gate", "invalid_output", "normal_latency", "model"]
)
async def test_adopting_the_source_does_not_relax_original_gates(
    policy_context: Context, damage: str
) -> None:
    async with v3_suite_scope(policy_context, M.NEW_CODE, damage) as (c, p):
        with pytest.raises(DBAPIError) as rejected:
            async with c.begin_nested():
                await _insert_suite(c, p)
        assert getattr(rejected.value.orig, "sqlstate", None) == "23514"


async def test_new_history_blocks_downgrade_before_function_changes(
    policy_context: Context,
) -> None:
    async with v3_suite_scope(policy_context, M.NEW_CODE) as (c, p):
        await _insert_suite(c, p)
        before, stored = await _catalog(c), await _stored_suite(c, p)
        with pytest.raises(DBAPIError) as rejected:
            async with c.begin_nested():
                await c.exec_driver_sql(M.DOWNGRADE_GUARD)
                await c.exec_driver_sql(
                    HELPER.replacement_sql(M.FUNCTION, M.updated_body(), M.original_body())
                )
        assert getattr(rejected.value.orig, "sqlstate", None) == "23514"
        assert await _catalog(c) == before
        assert await _stored_suite(c, p) == stored


async def test_guard_roundtrip_keeps_old_history_oids_permissions_and_constraints(
    policy_context: Context,
) -> None:
    current = import_module("migrations.versions.0102_m3_delivery_duty_suite")
    async with v3_suite_scope(policy_context, M.OLD_CODE) as (c, p):
        await _insert_suite(c, p)
        head = import_module("migrations.versions.0103_m3_citation_duty_suite")
        original_head = await _catalog(c)
        await c.exec_driver_sql(head.DOWNGRADE_GUARD)
        await c.exec_driver_sql(
            HELPER.replacement_sql(head.FUNCTION, head.updated_body(), head.original_body())
        )
        before, stored = await _catalog(c), await _stored_suite(c, p)
        await c.exec_driver_sql(current.DOWNGRADE_GUARD)
        await c.exec_driver_sql(current.unchanged_guards_sql())
        await c.exec_driver_sql(
            HELPER.replacement_sql(
                current.FUNCTION, current.updated_body(), current.original_body()
            )
        )
        after = await _catalog(c)
        assert [r[:-1] for r in after[0]] == [r[:-1] for r in before[0]]
        assert after[1:] == before[1:]
        assert [r for r in after[0] if r.proname != current.FUNCTION] == [
            r for r in before[0] if r.proname != current.FUNCTION
        ]
        assert (
            next(r.prosrc for r in after[0] if r.proname == current.FUNCTION)
            == current.original_body()
        )
        assert await _stored_suite(c, p) == stored
        await c.exec_driver_sql(
            HELPER.replacement_sql(
                current.FUNCTION, current.original_body(), current.updated_body()
            )
        )
        assert await _catalog(c) == before
        await c.exec_driver_sql(
            HELPER.replacement_sql(head.FUNCTION, head.original_body(), head.updated_body())
        )
        assert await _catalog(c) == original_head
