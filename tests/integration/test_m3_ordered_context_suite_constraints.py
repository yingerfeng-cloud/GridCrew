"""0092 real SQL Suite gates in rollback fixtures; no model, upload or full score claim."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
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
    ctx: Context, code: str, damage: str | None = None, *, current_guard: bool = False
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
        body["request_manifest"] = synthetic_request_manifest(version=3).model_dump(mode="json")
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
    role4 = import_module("migrations.versions.0093_m3_role_boundaries_v4")
    privacy = import_module("migrations.versions.0094_m3_privacy_witness_suite")
    native = import_module("migrations.versions.0096_m3_native_prompt_suite")
    approval = import_module("migrations.versions.0097_m3_approval_prompt_suite")
    integrity = import_module("migrations.versions.0095_m3_integrity_prompt_suite")
    latest = import_module("migrations.versions.0099_m3_exact_args_suite")
    role_scope = import_module("migrations.versions.0101_m3_role_scope_suite")
    delivery = import_module("migrations.versions.0102_m3_delivery_duty_suite")
    current_head = import_module("migrations.versions.0103_m3_citation_duty_suite")
    model_head = import_module("migrations.versions.0104_m3_terra_none")
    newest = import_module("migrations.versions.0105_m3_bound_input_suite")
    diagnostic = import_module("migrations.versions.0106_m3_calibration_test_costs")
    native_arguments = import_module("migrations.versions.0107_m3_native_argument_suite")
    role5 = import_module("migrations.versions.0108_m3_file_v3_roles")
    argument_keys = import_module("migrations.versions.0109_m3_native_argument_keys")
    composition = import_module("migrations.versions.0110_m3_file_composition")
    review_head = import_module("migrations.versions.0111_m3_delivery_review")
    assert M3_HEAD == review_head.revision and review_head.down_revision == composition.revision
    assert composition.down_revision == argument_keys.revision
    assert argument_keys.down_revision == role5.revision
    assert role5.down_revision == native_arguments.revision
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
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as c:
            from tests.integration.test_m3_fragment_context_suite_constraints import (
                _use_0109_guard,
                _use_0110_guard,
            )

            current_head_original = await function_catalog(c)
            await _use_0109_guard(c)
            await _use_0110_guard(c, "gridcrew_validate_position_blueprint")
            await c.exec_driver_sql(
                HELPER.replacement_sql(
                    argument_keys.FUNCTION,
                    argument_keys.updated_body(),
                    argument_keys.original_body(),
                )
            )
            await c.exec_driver_sql(
                HELPER.replacement_sql(role5.FUNCTION, role5.updated_body(), role5.original_body())
            )
            await c.exec_driver_sql(
                HELPER.replacement_sql(
                    native_arguments.FUNCTION,
                    native_arguments.updated_body(),
                    native_arguments.original_body(),
                )
            )
            await c.exec_driver_sql(
                HELPER.replacement_sql(
                    newest.FUNCTION, newest.updated_body(), newest.original_body()
                )
            )
            await c.exec_driver_sql(
                HELPER.replacement_sql(
                    current_head.FUNCTION, current_head.updated_body(), current_head.original_body()
                )
            )
            await c.exec_driver_sql(
                HELPER.replacement_sql(
                    delivery.FUNCTION, delivery.updated_body(), delivery.original_body()
                )
            )
            await c.exec_driver_sql(
                HELPER.replacement_sql(
                    role_scope.FUNCTION, role_scope.updated_body(), role_scope.original_body()
                )
            )
            await c.exec_driver_sql(
                HELPER.replacement_sql(
                    latest.FUNCTION, latest.updated_body(), latest.original_body()
                )
            )
            await c.exec_driver_sql(
                HELPER.replacement_sql(
                    approval.FUNCTION, approval.updated_body(), approval.original_body()
                )
            )
            await c.exec_driver_sql(
                HELPER.replacement_sql(
                    native.FUNCTION, native.updated_body(), native.original_body()
                )
            )
            await c.exec_driver_sql(
                HELPER.replacement_sql(
                    integrity.FUNCTION, integrity.updated_body(), integrity.original_body()
                )
            )
            await c.exec_driver_sql(
                HELPER.replacement_sql(
                    privacy.FUNCTION, privacy.updated_body(), privacy.original_body()
                )
            )
            await c.exec_driver_sql(
                HELPER.replacement_sql(
                    role4.FUNCTION_SUITE, role4.updated_suite_body(), role4.original_suite_body()
                )
            )
            head = await function_catalog(c)
            await c.exec_driver_sql(MIGRATION.unchanged_guards_sql())
            for row in head[0]:
                expected = (
                    MIGRATION.updated_body()
                    if row.proname == MIGRATION.FUNCTION
                    else PREVIOUS.updated_body(row.proname)
                )
                assert row.prosrc == expected
            await c.exec_driver_sql(
                HELPER.replacement_sql(
                    MIGRATION.FUNCTION, MIGRATION.updated_body(), MIGRATION.original_body()
                )
            )
            old = await function_catalog(c)
            assert [r[:-1] for r in old[0]] == [r[:-1] for r in head[0]]
            assert old[1] == head[1]
            await c.exec_driver_sql(MIGRATION.unchanged_guards_sql())
            await c.exec_driver_sql(
                HELPER.replacement_sql(
                    MIGRATION.FUNCTION, MIGRATION.original_body(), MIGRATION.updated_body()
                )
            )
            assert await function_catalog(c) == head
            with pytest.raises(DBAPIError, match="Unexpected original"):
                async with c.begin_nested():
                    await c.exec_driver_sql(
                        HELPER.replacement_sql(
                            MIGRATION.FUNCTION, MIGRATION.original_body(), MIGRATION.updated_body()
                        )
                    )
            assert await function_catalog(c) == head
            await c.exec_driver_sql(
                HELPER.replacement_sql(
                    role4.FUNCTION_SUITE, role4.original_suite_body(), role4.updated_suite_body()
                )
            )
            await c.exec_driver_sql(
                HELPER.replacement_sql(
                    privacy.FUNCTION, privacy.original_body(), privacy.updated_body()
                )
            )
            await c.exec_driver_sql(
                HELPER.replacement_sql(
                    integrity.FUNCTION, integrity.original_body(), integrity.updated_body()
                )
            )
            await c.exec_driver_sql(
                HELPER.replacement_sql(
                    native.FUNCTION, native.original_body(), native.updated_body()
                )
            )
            await c.exec_driver_sql(
                HELPER.replacement_sql(
                    approval.FUNCTION, approval.original_body(), approval.updated_body()
                )
            )
            await c.exec_driver_sql(
                HELPER.replacement_sql(
                    latest.FUNCTION, latest.original_body(), latest.updated_body()
                )
            )
            await c.exec_driver_sql(
                HELPER.replacement_sql(
                    role_scope.FUNCTION, role_scope.original_body(), role_scope.updated_body()
                )
            )
            await c.exec_driver_sql(
                HELPER.replacement_sql(
                    delivery.FUNCTION, delivery.original_body(), delivery.updated_body()
                )
            )
            await c.exec_driver_sql(
                HELPER.replacement_sql(
                    current_head.FUNCTION, current_head.original_body(), current_head.updated_body()
                )
            )
            await c.exec_driver_sql(
                HELPER.replacement_sql(
                    newest.FUNCTION, newest.original_body(), newest.updated_body()
                )
            )
            await c.exec_driver_sql(
                HELPER.replacement_sql(
                    native_arguments.FUNCTION,
                    native_arguments.original_body(),
                    native_arguments.updated_body(),
                )
            )
            await c.exec_driver_sql(
                HELPER.replacement_sql(role5.FUNCTION, role5.original_body(), role5.updated_body())
            )
            await c.exec_driver_sql(
                HELPER.replacement_sql(
                    argument_keys.FUNCTION,
                    argument_keys.original_body(),
                    argument_keys.updated_body(),
                )
            )
            await c.exec_driver_sql(
                HELPER.replacement_sql(
                    composition.FUNCTION, composition.original_body(), composition.updated_body()
                )
            )
            assert await function_catalog(c) == current_head_original
            await c.rollback()
            assert await function_catalog(c) == current_head_original
    finally:
        await engine.dispose()
