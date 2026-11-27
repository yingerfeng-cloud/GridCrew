"""Required native Role4 guard tests; not run by offline preparation or semantic proof."""

import copy
import json
from importlib import import_module
from uuid import UUID

import pytest
from gridcrew_application.position_blueprints import platform_position_templates
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.integration.test_m3_assembly_draft_api import drafts as drafts
from tests.integration.test_m3_fragment_context_suite_constraints import _insert_suite
from tests.integration.test_m3_ordered_context_suite_constraints import v3_suite_scope
from tests.integration.test_m3_position_blueprints import blueprints as blueprints
from tests.integration.test_m3_registry_api import Context
from tests.integration.test_m3_registry_api import context as context
from tests.integration.test_m3_role_v2_constraints import _import
from tests.integration.test_m3_runtime_policy_api import policy_context as policy_context

pytestmark = pytest.mark.integration
MIGRATION = import_module("migrations.versions.0093_m3_role_boundaries_v4")
HELPER = import_module("migrations.versions.0062_m3_estimated_decision_graph")


@pytest.mark.parametrize("key", ["source_cite", "file_verify", "delivery_review"])
async def test_actual_role4_import_keeps_exact_new_body_and_same_authority(
    blueprints: Context, key: str
) -> None:
    ctx = blueprints
    receipt = await _import(ctx, key, 4)
    source = next(item for item in platform_position_templates(version=4) if item.key == key)
    assert receipt["platform_source"] == {"key": key, "version": 4, "checksum": source.checksum}
    async with ctx.engine.connect() as c:
        body = await c.scalar(
            text("SELECT responsibilities FROM position_template_versions WHERE template_id=:id"),
            {"id": UUID(receipt["template_id"])},
        )
        assert body["items"] == list(source.responsibilities)
        assert body["assembly"]["prohibited_goals"] == list(source.prohibited_goals)
        assert body["assembly"]["grants_permissions"] is False
        assert body["assembly"]["maximum_normal_autonomy"] == 2
        assert body["assembly"]["isolated_write_requires_approval"] is True


@pytest.mark.parametrize("damage", ["old_duty", "old_boundary", "old_source", "unknown_version"])
async def test_rehashed_role4_profile_cannot_restore_old_scope_or_forge_source(
    blueprints: Context, damage: str
) -> None:
    ctx = blueprints
    receipt = await _import(ctx, "file_verify", 4)
    async with ctx.engine.begin() as c:
        row = (
            await c.execute(
                text(
                    "SELECT name,responsibilities FROM position_template_versions "
                    "WHERE template_id=:id"
                ),
                {"id": UUID(receipt["template_id"])},
            )
        ).one()
        body = copy.deepcopy(row.responsibilities)
        blueprint = body["assembly"]
        previous = next(
            item for item in platform_position_templates(version=3) if item.key == "file_verify"
        )
        if damage == "old_duty":
            body["items"][1] = previous.responsibilities[1]
        elif damage == "old_boundary":
            blueprint["prohibited_goals"][-1] = previous.prohibited_goals[-1]
        elif damage == "old_source":
            blueprint["platform_source"] = {
                "key": previous.key,
                "version": 3,
                "checksum": previous.checksum,
            }
        else:
            blueprint["platform_source"]["version"] = 5
        checksum = payload_checksum(
            {
                "schema_version": 2,
                "name": row.name,
                "responsibilities": body["items"],
                "blueprint": blueprint,
            }
        )
        with pytest.raises(DBAPIError, match="platform template differs") as rejected:
            async with c.begin_nested():
                await c.execute(
                    text(
                        "INSERT INTO position_template_versions "
                        "(tenant_id,template_id,version,name,responsibilities,"
                        "schema_version,checksum,created_by) "
                        "VALUES (:tenant,:id,2,:name,CAST(:body AS jsonb),2,:checksum,:owner)"
                    ),
                    {
                        "tenant": ctx.ids["tenant"],
                        "id": UUID(receipt["template_id"]),
                        "name": row.name,
                        "body": json.dumps(body),
                        "checksum": checksum,
                        "owner": ctx.ids["owner"],
                    },
                )
        assert getattr(rejected.value.orig, "sqlstate", None) == "23514"


async def test_role4_history_is_immutable_and_blocks_downgrade(blueprints: Context) -> None:
    ctx = blueprints
    receipt = await _import(ctx, "file_verify", 4)
    async with ctx.engine.begin() as c:
        query = text("SELECT to_jsonb(v) FROM position_template_versions v WHERE template_id=:id")
        params = {"id": UUID(receipt["template_id"])}
        original = await c.scalar(query, params)
        for statement in (
            MIGRATION.DOWNGRADE_GUARD,
            "UPDATE position_template_versions SET checksum=repeat('f',64) WHERE template_id=:id",
            "DELETE FROM position_template_versions WHERE template_id=:id",
        ):
            with pytest.raises(DBAPIError) as rejected:
                async with c.begin_nested():
                    if statement == MIGRATION.DOWNGRADE_GUARD:
                        await c.exec_driver_sql(statement)
                    else:
                        await c.execute(text(statement), params)
            assert getattr(rejected.value.orig, "sqlstate", None) == (
                "23514" if statement == MIGRATION.DOWNGRADE_GUARD else "55000"
            )
            assert await c.scalar(query, params) == original


@pytest.mark.parametrize("code", [MIGRATION.NEW_CODE, MIGRATION.SUITE.NEW_CODE])
async def test_current_and_0092_scorer_pins_remain_valid_native_sources(
    policy_context: Context, code: str
) -> None:
    # The original deferred fixture stays incomplete; only native immediate guards
    # are tested inside a rollback. No evaluation score or provider run is claimed.
    async with v3_suite_scope(policy_context, code) as (c, params):
        await _insert_suite(c, params)


async def test_role4_upgrade_roundtrip_preserves_function_metadata_and_all_triggers(
    blueprints: Context,
) -> None:
    async with blueprints.engine.connect() as c:
        catalog = text(
            "SELECT proname,oid::bigint,proowner::bigint,prolang::bigint,prosecdef,"
            "proleakproof,provolatile,proparallel,proconfig,proacl::text,prosrc FROM pg_proc "
            "WHERE oid IN ('public.gridcrew_validate_position_blueprint()'::regprocedure,"
            "'public.gridcrew_suite_version_guard()'::regprocedure) ORDER BY proname"
        )
        trigger_query = text(
            "SELECT oid,tgname,tgfoid,tgtype,tgenabled,tgdeferrable,tginitdeferred FROM pg_trigger "
            "WHERE tgfoid IN ('public.gridcrew_validate_position_blueprint()'::regprocedure,"
            "'public.gridcrew_suite_version_guard()'::regprocedure) ORDER BY oid"
        )
        from tests.integration.test_m3_fragment_context_suite_constraints import (
            _use_0109_guard,
            _use_0110_guard,
        )

        current_head_original = (await c.execute(catalog)).all()
        await _use_0109_guard(c)
        await _use_0110_guard(c, "gridcrew_validate_position_blueprint")
        argument_keys = import_module("migrations.versions.0109_m3_native_argument_keys")
        await c.exec_driver_sql(
            HELPER.replacement_sql(
                argument_keys.FUNCTION, argument_keys.updated_body(), argument_keys.original_body()
            )
        )
        role5 = import_module("migrations.versions.0108_m3_file_v3_roles")
        before5, after5 = role5.original_bodies(), role5.updated_bodies()
        for name in reversed(before5):
            await c.exec_driver_sql(HELPER.replacement_sql(name, after5[name], before5[name]))
        privacy = import_module("migrations.versions.0094_m3_privacy_witness_suite")
        native = import_module("migrations.versions.0096_m3_native_prompt_suite")
        approval = import_module("migrations.versions.0097_m3_approval_prompt_suite")
        exact_args = import_module("migrations.versions.0099_m3_exact_args_suite")
        role_scope = import_module("migrations.versions.0101_m3_role_scope_suite")
        delivery = import_module("migrations.versions.0102_m3_delivery_duty_suite")
        citation = import_module("migrations.versions.0103_m3_citation_duty_suite")
        assert citation.PREVIOUS is delivery
        bound_input = import_module("migrations.versions.0105_m3_bound_input_suite")
        assert bound_input.PREVIOUS is citation
        native_arguments = import_module("migrations.versions.0107_m3_native_argument_suite")
        await c.exec_driver_sql(
            HELPER.replacement_sql(
                native_arguments.FUNCTION,
                native_arguments.updated_body(),
                native_arguments.original_body(),
            )
        )
        await c.exec_driver_sql(
            HELPER.replacement_sql(
                bound_input.FUNCTION, bound_input.updated_body(), bound_input.original_body()
            )
        )
        integrity = import_module("migrations.versions.0095_m3_integrity_prompt_suite")
        await c.exec_driver_sql(
            HELPER.replacement_sql(
                citation.FUNCTION, citation.updated_body(), citation.original_body()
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
                exact_args.FUNCTION, exact_args.updated_body(), exact_args.original_body()
            )
        )
        await c.exec_driver_sql(
            HELPER.replacement_sql(
                approval.FUNCTION, approval.updated_body(), approval.original_body()
            )
        )
        await c.exec_driver_sql(
            HELPER.replacement_sql(native.FUNCTION, native.updated_body(), native.original_body())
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
        original = (await c.execute(catalog)).all()
        triggers = (await c.execute(trigger_query)).all()
        before, after = MIGRATION.original_bodies(), MIGRATION.updated_bodies()
        assert {row.proname: row.prosrc for row in original} == after
        for name in reversed(before):
            await c.exec_driver_sql(HELPER.replacement_sql(name, after[name], before[name]))
        previous = (await c.execute(catalog)).all()
        assert [row[:-1] for row in previous] == [row[:-1] for row in original]
        assert {row.proname: row.prosrc for row in previous} == before
        assert (await c.execute(trigger_query)).all() == triggers
        for name in before:
            await c.exec_driver_sql(HELPER.replacement_sql(name, before[name], after[name]))
        assert (await c.execute(catalog)).all() == original
        for name in before:
            with pytest.raises(DBAPIError, match="Unexpected original"):
                async with c.begin_nested():
                    await c.exec_driver_sql(HELPER.replacement_sql(name, before[name], after[name]))
        assert (await c.execute(catalog)).all() == original
        assert (await c.execute(trigger_query)).all() == triggers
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
            HELPER.replacement_sql(native.FUNCTION, native.original_body(), native.updated_body())
        )
        await c.exec_driver_sql(
            HELPER.replacement_sql(
                approval.FUNCTION, approval.original_body(), approval.updated_body()
            )
        )
        await c.exec_driver_sql(
            HELPER.replacement_sql(
                exact_args.FUNCTION, exact_args.original_body(), exact_args.updated_body()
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
                citation.FUNCTION, citation.original_body(), citation.updated_body()
            )
        )
        await c.exec_driver_sql(
            HELPER.replacement_sql(
                bound_input.FUNCTION, bound_input.original_body(), bound_input.updated_body()
            )
        )
        await c.exec_driver_sql(
            HELPER.replacement_sql(
                native_arguments.FUNCTION,
                native_arguments.original_body(),
                native_arguments.updated_body(),
            )
        )
        for name in before5:
            await c.exec_driver_sql(HELPER.replacement_sql(name, before5[name], after5[name]))
        await c.exec_driver_sql(
            HELPER.replacement_sql(
                argument_keys.FUNCTION, argument_keys.original_body(), argument_keys.updated_body()
            )
        )
        composition = import_module("migrations.versions.0110_m3_file_composition")
        await c.exec_driver_sql(
            HELPER.replacement_sql(
                composition.FUNCTION, composition.original_body(), composition.updated_body()
            )
        )
        review = import_module("migrations.versions.0111_m3_delivery_review")
        await c.exec_driver_sql(
            HELPER.replacement_sql(
                review.FUNCTION_TEMPLATE,
                review.original_template_body(),
                review.updated_template_body(),
            )
        )
        compact = import_module("migrations.versions.0113_m3_compact_prompt29")
        await c.exec_driver_sql(
            HELPER.replacement_sql(
                compact.FUNCTION, compact.original_body(), compact.updated_body()
            )
        )
        for revision in (
            "0114_m3_review_prompt30",
            "0115_m3_review_plan_inputs",
            "0116_m3_repair_feedback",
        ):
            dependencies = import_module("migrations.versions." + revision)
            await c.exec_driver_sql(
                HELPER.replacement_sql(
                    dependencies.FUNCTION,
                    dependencies.original_body(),
                    dependencies.updated_body(),
                )
            )
        historical_fields = import_module("migrations.versions.0117_m3_historical_source_fields")
        for name in historical_fields.PRIOR.FUNCTIONS:
            await c.exec_driver_sql(
                HELPER.replacement_sql(
                    name,
                    historical_fields.original_body(name),
                    historical_fields.updated_body(name),
                )
            )
        for revision in ("0118_m3_review_pair_limits", "0119_m3_file_byte_locators"):
            scorer = import_module("migrations.versions." + revision)
            await c.exec_driver_sql(
                HELPER.replacement_sql(
                    scorer.FUNCTION, scorer.original_body(), scorer.updated_body()
                )
            )
        assert (await c.execute(catalog)).all() == current_head_original
        assert (await c.execute(trigger_query)).all() == triggers
        await c.rollback()
        assert (await c.execute(catalog)).all() == current_head_original
