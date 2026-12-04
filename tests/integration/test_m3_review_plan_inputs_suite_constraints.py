"""Exact PostgreSQL scorer adoption retains old Suites and original gates."""

import json
from importlib import import_module
from types import ModuleType

import pytest
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy.exc import DBAPIError

from tests.integration.test_m3_fragment_context_suite_constraints import (
    _insert_suite,
    _use_0115_guard,
    _use_0116_guards,
)
from tests.integration.test_m3_ordered_context_suite_constraints import v3_suite_scope
from tests.integration.test_m3_privacy_witness_suite_constraints import _catalog, _stored_suite
from tests.integration.test_m3_registry_api import Context
from tests.integration.test_m3_registry_api import context as context
from tests.integration.test_m3_runtime_policy_api import policy_context as policy_context

pytestmark = pytest.mark.integration
PREVIOUS = import_module("migrations.versions.0115_m3_review_plan_inputs")
M = import_module("migrations.versions.0116_m3_repair_feedback")
REVIEW_LIMITS = import_module("migrations.versions.0118_m3_review_pair_limits")
FILE_LOCATORS = import_module("migrations.versions.0119_m3_file_byte_locators")
HELPER = import_module("migrations.versions.0062_m3_estimated_decision_graph")


@pytest.mark.parametrize(
    "code",
    [
        PREVIOUS.OLD_CODE,
        PREVIOUS.NEW_CODE,
        M.NEW_CODE,
        REVIEW_LIMITS.NEW_CODE,
        FILE_LOCATORS.NEW_CODE,
    ],
)
async def test_original_and_new_exact_sources_are_admitted(
    policy_context: Context,
    code: str,
) -> None:
    async with v3_suite_scope(policy_context, code, current_guard=True) as (c, p):
        await _insert_suite(c, p)
        assert await _stored_suite(c, p) is not None


@pytest.mark.parametrize(
    "code", [M.OLD_CODE, M.NEW_CODE, REVIEW_LIMITS.NEW_CODE, FILE_LOCATORS.NEW_CODE]
)
async def test_historical_field_request_needs_its_exact_scorer_and_preserves_dataset_history(
    policy_context: Context,
    code: str,
) -> None:
    fields = import_module("migrations.versions.0117_m3_historical_source_fields")
    async with v3_suite_scope(policy_context, code, current_guard=True, request_version=4) as (
        c,
        p,
    ):
        if code in (M.NEW_CODE, REVIEW_LIMITS.NEW_CODE, FILE_LOCATORS.NEW_CODE):
            await _insert_suite(c, p)
            assert await _stored_suite(c, p) is not None
        else:
            with pytest.raises(DBAPIError, match="exact manifest and observer") as rejected:
                async with c.begin_nested():
                    await _insert_suite(c, p)
            assert getattr(rejected.value.orig, "sqlstate", None) == "23514"
        with pytest.raises(DBAPIError, match="Dataset prevents downgrade"):
            async with c.begin_nested():
                await c.exec_driver_sql(fields.DOWNGRADE_GUARD)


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


@pytest.mark.parametrize("migration", [PREVIOUS, M], ids=lambda migration: migration.revision)
async def test_exact_roundtrip_preserves_old_suite_oids_acls_and_all_other_guards(
    policy_context: Context,
    migration: ModuleType,
) -> None:
    async with v3_suite_scope(policy_context, migration.OLD_CODE, current_guard=True) as (c, p):
        await _use_0116_guards(c)
        if migration is PREVIOUS:
            await _use_0115_guard(c, migration.FUNCTION)
        await _insert_suite(c, p)
        before, stored = await _catalog(c), await _stored_suite(c, p)
        await c.exec_driver_sql(migration.unchanged_guards_sql())
        await c.exec_driver_sql(
            HELPER.replacement_sql(
                migration.FUNCTION, migration.updated_body(), migration.original_body()
            )
        )
        assert await _stored_suite(c, p) == stored
        reverted = await _catalog(c)
        assert [row[:-1] for row in reverted[0]] == [row[:-1] for row in before[0]]
        assert reverted[1:] == before[1:]
        await c.exec_driver_sql(
            HELPER.replacement_sql(
                migration.FUNCTION, migration.original_body(), migration.updated_body()
            )
        )
        assert await _catalog(c) == before


@pytest.mark.parametrize(
    "migration",
    [PREVIOUS, M, REVIEW_LIMITS, FILE_LOCATORS],
    ids=lambda migration: migration.revision,
)
async def test_new_suite_history_prevents_downgrade_and_mutation(
    policy_context: Context, migration: ModuleType
) -> None:
    async with v3_suite_scope(policy_context, migration.NEW_CODE, current_guard=True) as (c, p):
        await _insert_suite(c, p)
        before = await _stored_suite(c, p)
        with pytest.raises(DBAPIError) as rejected:
            async with c.begin_nested():
                await c.exec_driver_sql(migration.DOWNGRADE_GUARD)
        assert getattr(rejected.value.orig, "sqlstate", None) == "23514"
        assert await _stored_suite(c, p) == before
