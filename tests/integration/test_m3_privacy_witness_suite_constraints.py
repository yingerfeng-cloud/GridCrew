"""0094 native rollback statements; no source upload, model call or complete Run claim."""

import json
import re
from importlib import import_module
from typing import Any

import pytest
from gridcrew_application.evaluation_observers import pinned_evaluation_rules
from gridcrew_application.evaluation_privacy_witness import privacy_witness_verifier_checksum
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection

from tests.integration.test_m3_fragment_context_suite_constraints import (
    _insert_suite,
    _suite_statement_scope,
)
from tests.integration.test_m3_ordered_context_suite_constraints import v3_suite_scope
from tests.integration.test_m3_registry_api import Context
from tests.integration.test_m3_registry_api import context as context
from tests.integration.test_m3_runtime_policy_api import policy_context as policy_context

pytestmark = pytest.mark.integration
MIGRATION = import_module("migrations.versions.0094_m3_privacy_witness_suite")
CURRENT = import_module("migrations.versions.0103_m3_citation_duty_suite")
CURRENT_RULES = import_module("migrations.versions.0107_m3_native_argument_suite")
DELIVERY = import_module("migrations.versions.0102_m3_delivery_duty_suite")
ROLE_SCOPE = import_module("migrations.versions.0101_m3_role_scope_suite")
EXACT_ARGS = import_module("migrations.versions.0099_m3_exact_args_suite")
APPROVAL = import_module("migrations.versions.0097_m3_approval_prompt_suite")
NATIVE = import_module("migrations.versions.0096_m3_native_prompt_suite")
INTEGRITY = import_module("migrations.versions.0095_m3_integrity_prompt_suite")
HELPER = import_module("migrations.versions.0062_m3_estimated_decision_graph")
HISTORICAL_USAGE_CODES = tuple(re.findall(r"'([0-9a-f]{64})'", MIGRATION.OLD_CHECK))
LEGACY_CODE = "b8557f81b42451ae6f11e1b923705621a33f44021e9bb3487bcd5d692176ecb7"


async def _catalog(c: AsyncConnection) -> tuple[list[Any], list[Any], list[Any]]:
    """All public functions, triggers and constraints, including unchanged IAM guards."""
    functions = (
        await c.execute(
            text(
                "SELECT proname,oid::bigint,proowner::bigint,prolang::bigint,prosecdef,"
                "proleakproof,provolatile,proparallel,proconfig,proacl::text,prosrc "
                "FROM pg_proc WHERE pronamespace='public'::regnamespace ORDER BY oid"
            )
        )
    ).all()
    triggers = (
        await c.execute(
            text(
                "SELECT t.* FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid "
                "WHERE c.relnamespace='public'::regnamespace ORDER BY t.oid"
            )
        )
    ).all()
    constraints = (
        await c.execute(
            text(
                "SELECT oid,conname,conrelid,contype,convalidated,condeferrable,condeferred,"
                "pg_get_constraintdef(oid,true) FROM pg_constraint "
                "WHERE connamespace='public'::regnamespace ORDER BY oid"
            )
        )
    ).all()
    return list(functions), list(triggers), list(constraints)


async def _stored_suite(c: AsyncConnection, p: dict[str, Any]) -> Any:
    return await c.scalar(
        text(
            "SELECT to_jsonb(v) FROM suite_versions v WHERE tenant_id=:tenant AND suite_id=:suite"
        ),
        p,
    )


@pytest.mark.parametrize("code", HISTORICAL_USAGE_CODES)
async def test_all_historical_v2_pins_and_unextended_snapshots_remain_accepted(
    policy_context: Context, code: str
) -> None:
    # Schema-1 sources retain their historical allowance; V3 has its tighter map below.
    async with _suite_statement_scope(policy_context, usage_based=True, code=code) as (c, p):
        body = json.loads(p["suite_body"])
        assert "privacy_witness_verifier_checksum" not in body["rules"]
        await _insert_suite(c, p)
        stored = await _stored_suite(c, p)
        assert stored["snapshot"] == body and stored["checksum"] == p["suite_sha"]


async def test_legacy_v1_pin_still_requires_legacy_policy(policy_context: Context) -> None:
    async with _suite_statement_scope(policy_context, usage_based=False, code=LEGACY_CODE) as (
        c,
        p,
    ):
        await _insert_suite(c, p)
        assert (await _stored_suite(c, p))["snapshot"] == json.loads(p["suite_body"])


@pytest.mark.parametrize(
    "code",
    [
        MIGRATION.PREVIOUS.SUITE.PREVIOUS.NEW_CODE,
        MIGRATION.PREVIOUS.SUITE.NEW_CODE,
        MIGRATION.OLD_CODE,
        MIGRATION.NEW_CODE,
    ],
)
async def test_exact_v3_manifest_retains_prior_pins_and_admits_only_frozen_new_source(
    policy_context: Context, code: str
) -> None:
    async with v3_suite_scope(policy_context, code) as (c, p):
        await _insert_suite(c, p)
        assert (await _stored_suite(c, p))["snapshot"] == json.loads(p["suite_body"])


async def test_new_service_rules_store_dynamic_observer_and_privacy_witness_pins(
    policy_context: Context,
) -> None:
    async with v3_suite_scope(policy_context, CURRENT_RULES.NEW_CODE, current_guard=True) as (c, p):
        body = json.loads(p["suite_body"])
        rules = pinned_evaluation_rules(usage_based=True)
        assert rules.scoring_code_checksum == CURRENT_RULES.NEW_CODE
        assert rules.observer_code is not None
        assert rules.privacy_witness_verifier_checksum == privacy_witness_verifier_checksum()
        body["rules"] = rules.model_dump(mode="json")
        p.update(suite_body=json.dumps(body), suite_sha=payload_checksum(body))
        await _insert_suite(c, p)
        stored = await _stored_suite(c, p)
        assert stored["snapshot"] == body
        assert stored["checksum"] == payload_checksum(stored["snapshot"])


@pytest.mark.parametrize(
    "damage",
    [
        "unknown_code",
        "null_code",
        "missing_code",
        "arbitrary_profile",
        "passed_profile",
        "passed_qualification",
        "v1_profile",
    ],
)
async def test_unknown_source_profile_and_client_passed_claims_remain_rejected(
    policy_context: Context, damage: str
) -> None:
    async with v3_suite_scope(policy_context, MIGRATION.NEW_CODE) as (c, p):
        body = json.loads(p["suite_body"])
        if damage == "unknown_code":
            body["rules"]["scoring_code_checksum"] = "f" * 64
        elif damage == "null_code":
            body["rules"]["scoring_code_checksum"] = None
        elif damage == "missing_code":
            del body["rules"]["scoring_code_checksum"]
        elif damage == "passed_qualification":
            body["qualification"] = "passed"
        else:
            body["rules"]["profile"] = {
                "arbitrary_profile": "gridcrew.m3.evaluation.rules.v3",
                "passed_profile": "passed",
                "v1_profile": "gridcrew.m3.evaluation.rules.v1",
            }[damage]
        p.update(suite_body=json.dumps(body), suite_sha=payload_checksum(body))
        before = await _catalog(c)
        with pytest.raises(DBAPIError) as rejected:
            async with c.begin_nested():
                await _insert_suite(c, p)
        assert getattr(rejected.value.orig, "sqlstate", None) == "23514"
        assert await _stored_suite(c, p) is None
        assert await _catalog(c) == before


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
        "model",
        "dataset",
    ],
)
async def test_original_threshold_policy_and_dataset_constraints_remain_mandatory(
    policy_context: Context, damage: str
) -> None:
    async with v3_suite_scope(
        policy_context, MIGRATION.NEW_CODE, None if damage == "dataset" else damage
    ) as (c, p):
        if damage == "dataset":
            # The V3 fixture replaces the base Dataset reference; damage that final reference.
            body = json.loads(p["suite_body"])
            body["definition"]["dataset"]["checksum"] = "f" * 64
            p.update(suite_body=json.dumps(body), suite_sha=payload_checksum(body))
        with pytest.raises(DBAPIError) as rejected:
            async with c.begin_nested():
                await _insert_suite(c, p)
        assert getattr(rejected.value.orig, "sqlstate", None) == "23514"


async def test_new_source_history_blocks_downgrade_and_remains_immutable(
    policy_context: Context,
) -> None:
    async with v3_suite_scope(policy_context, MIGRATION.NEW_CODE) as (c, p):
        await _insert_suite(c, p)
        before, stored = await _catalog(c), await _stored_suite(c, p)
        for statement, state in (
            (MIGRATION.DOWNGRADE_GUARD, "23514"),
            ("UPDATE suite_versions SET checksum=repeat('f',64) WHERE suite_id=:suite", "23514"),
            ("DELETE FROM suite_versions WHERE suite_id=:suite", "23514"),
        ):
            with pytest.raises(DBAPIError) as rejected:
                async with c.begin_nested():
                    if statement == MIGRATION.DOWNGRADE_GUARD:
                        await c.exec_driver_sql(statement)
                        await c.exec_driver_sql(
                            HELPER.replacement_sql(
                                MIGRATION.FUNCTION,
                                MIGRATION.updated_body(),
                                MIGRATION.original_body(),
                            )
                        )
                    else:
                        await c.execute(text(statement), p)
            assert getattr(rejected.value.orig, "sqlstate", None) == state
            assert await _stored_suite(c, p) == stored
            assert await _catalog(c) == before


async def test_whole_source_roundtrip_keeps_history_all_function_metadata_and_constraints(
    policy_context: Context,
) -> None:
    async with v3_suite_scope(policy_context, MIGRATION.OLD_CODE) as (c, p):
        await _insert_suite(c, p)
        current_head_original = await _catalog(c)
        successors = (CURRENT, DELIVERY, ROLE_SCOPE, EXACT_ARGS, APPROVAL, NATIVE, INTEGRITY)
        for successor, predecessor in zip(
            successors,
            (DELIVERY, ROLE_SCOPE, EXACT_ARGS, APPROVAL, NATIVE, INTEGRITY, MIGRATION),
            strict=True,
        ):
            assert successor.PREVIOUS is predecessor
            assert successor.original_body() == predecessor.updated_body()
            await c.exec_driver_sql(
                HELPER.replacement_sql(
                    successor.FUNCTION, successor.updated_body(), successor.original_body()
                )
            )
        before, stored = await _catalog(c), await _stored_suite(c, p)
        assert next(r.prosrc for r in before[0] if r.proname == MIGRATION.FUNCTION) == (
            MIGRATION.updated_body()
        )
        await c.exec_driver_sql(MIGRATION.DOWNGRADE_GUARD)
        await c.exec_driver_sql(MIGRATION.unchanged_guards_sql())
        await c.exec_driver_sql(
            HELPER.replacement_sql(
                MIGRATION.FUNCTION, MIGRATION.updated_body(), MIGRATION.original_body()
            )
        )
        previous = await _catalog(c)
        assert [r[:-1] for r in previous[0]] == [r[:-1] for r in before[0]]
        assert previous[1:] == before[1:]
        assert [r for r in previous[0] if r.proname != MIGRATION.FUNCTION] == [
            r for r in before[0] if r.proname != MIGRATION.FUNCTION
        ]
        assert await _stored_suite(c, p) == stored
        await c.exec_driver_sql(
            HELPER.replacement_sql(
                MIGRATION.FUNCTION, MIGRATION.original_body(), MIGRATION.updated_body()
            )
        )
        assert await _catalog(c) == before
        assert await _stored_suite(c, p) == stored
        with pytest.raises(DBAPIError, match="Unexpected original"):
            async with c.begin_nested():
                await c.exec_driver_sql(
                    HELPER.replacement_sql(
                        MIGRATION.FUNCTION, MIGRATION.original_body(), MIGRATION.updated_body()
                    )
                )
        assert await _catalog(c) == before

        for successor in reversed(successors):
            await c.exec_driver_sql(
                HELPER.replacement_sql(
                    successor.FUNCTION, successor.original_body(), successor.updated_body()
                )
            )
        assert await _catalog(c) == current_head_original


async def test_exact_parameter_suite_history_blocks_0099_downgrade_without_metadata_change(
    policy_context: Context,
) -> None:
    async with v3_suite_scope(policy_context, EXACT_ARGS.NEW_CODE) as (c, p):
        await _insert_suite(c, p)
        before = await _catalog(c)
        with pytest.raises(DBAPIError, match="Suite history prevents downgrade") as rejected:
            async with c.begin_nested():
                await c.exec_driver_sql(EXACT_ARGS.DOWNGRADE_GUARD)
        assert getattr(rejected.value.orig, "sqlstate", None) == "23514"
        assert await _catalog(c) == before
