"""Real PostgreSQL source adoption, unchanged gates, and immutable Suite history."""

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from importlib import import_module
from typing import Any

import pytest
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection

from tests.integration.test_m3_fragment_context_suite_constraints import (
    _insert_suite,
    _use_0107_guard,
)
from tests.integration.test_m3_ordered_context_suite_constraints import v3_suite_scope
from tests.integration.test_m3_privacy_witness_suite_constraints import _catalog, _stored_suite
from tests.integration.test_m3_registry_api import Context
from tests.integration.test_m3_registry_api import context as context
from tests.integration.test_m3_runtime_policy_api import policy_context as policy_context

pytestmark = pytest.mark.integration
M = import_module("migrations.versions.0107_m3_native_argument_suite")
HELPER = import_module("migrations.versions.0062_m3_estimated_decision_graph")


@asynccontextmanager
async def native_argument_suite_scope(
    ctx: Context, code: str, damage: str | None = None, *, current_guard: bool
) -> AsyncIterator[tuple[AsyncConnection, dict[str, Any]]]:
    assert current_guard
    async with v3_suite_scope(ctx, code, damage, current_guard=True) as (c, p):
        await _use_0107_guard(c)
        yield c, p


@pytest.mark.parametrize("code", [M.OLD_CODE, M.NEW_CODE])
async def test_exact_previous_and_native_argument_sources_are_admitted(
    policy_context: Context, code: str
) -> None:
    async with native_argument_suite_scope(policy_context, code, current_guard=True) as (c, p):
        await _insert_suite(c, p)
        assert await _stored_suite(c, p) is not None


@pytest.mark.parametrize("code", [None, "f" * 64])
async def test_unadopted_or_missing_source_is_rejected_without_metadata_change(
    policy_context: Context, code: str | None
) -> None:
    async with native_argument_suite_scope(policy_context, M.NEW_CODE, current_guard=True) as (
        c,
        p,
    ):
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
    async with native_argument_suite_scope(
        policy_context, M.NEW_CODE, damage, current_guard=True
    ) as (c, p):
        with pytest.raises(DBAPIError) as rejected:
            async with c.begin_nested():
                await _insert_suite(c, p)
        assert getattr(rejected.value.orig, "sqlstate", None) == "23514"


async def test_new_history_blocks_downgrade_before_function_changes(
    policy_context: Context,
) -> None:
    async with native_argument_suite_scope(policy_context, M.NEW_CODE, current_guard=True) as (
        c,
        p,
    ):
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
    async with native_argument_suite_scope(policy_context, M.OLD_CODE, current_guard=True) as (
        c,
        p,
    ):
        await _insert_suite(c, p)
        before, stored = await _catalog(c), await _stored_suite(c, p)
        await c.exec_driver_sql(M.DOWNGRADE_GUARD)
        await c.exec_driver_sql(M.unchanged_guards_sql())
        await c.exec_driver_sql(
            HELPER.replacement_sql(M.FUNCTION, M.updated_body(), M.original_body())
        )
        after = await _catalog(c)
        assert [r[:-1] for r in after[0]] == [r[:-1] for r in before[0]]
        assert after[1:] == before[1:]
        assert [r for r in after[0] if r.proname != M.FUNCTION] == [
            r for r in before[0] if r.proname != M.FUNCTION
        ]
        assert next(r.prosrc for r in after[0] if r.proname == M.FUNCTION) == M.original_body()
        assert await _stored_suite(c, p) == stored
        await c.exec_driver_sql(
            HELPER.replacement_sql(M.FUNCTION, M.original_body(), M.updated_body())
        )
        assert await _catalog(c) == before
