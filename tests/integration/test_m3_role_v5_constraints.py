"""Real PostgreSQL Role5/FileV3 guards, rollback, and historical-source preservation."""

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
from tests.integration.test_m3_privacy_witness_suite_constraints import _catalog, _stored_suite
from tests.integration.test_m3_registry_api import Context
from tests.integration.test_m3_registry_api import context as context
from tests.integration.test_m3_role_v2_constraints import _import
from tests.integration.test_m3_runtime_policy_api import policy_context as policy_context

pytestmark = pytest.mark.integration
M = import_module("migrations.versions.0108_m3_file_v3_roles")
HELPER = import_module("migrations.versions.0062_m3_estimated_decision_graph")


@pytest.mark.parametrize("key", ["source_cite", "file_verify", "delivery_review"])
async def test_actual_v5_import_declares_file_v3_and_keeps_original_authority(
    blueprints: Context, key: str
) -> None:
    ctx = blueprints
    receipt = await _import(ctx, key, 5)
    source = next(s for s in platform_position_templates(version=5) if s.key == key)
    assert receipt["platform_source"] == {"key": key, "version": 5, "checksum": source.checksum}
    async with ctx.engine.connect() as c:
        body = await c.scalar(
            text("SELECT responsibilities FROM position_template_versions WHERE template_id=:id"),
            {"id": UUID(receipt["template_id"])},
        )
        assert body["items"] == list(source.responsibilities)
        blueprint = body["assembly"]
        assert blueprint["prohibited_goals"] == list(source.prohibited_goals)
        assert blueprint["grants_permissions"] is False
        assert blueprint["maximum_normal_autonomy"] == 2
        assert blueprint["isolated_write_requires_approval"] is True
        bindings = {item["binding_id"] for item in blueprint["capability_requirements"]}
        assert "gridcrew.m3.file.verify.skill.v3" in bindings
        assert "gridcrew.m3.file.verify.skill.v2" not in bindings


@pytest.mark.parametrize("damage", ["old_capability", "old_duty", "forged_source"])
async def test_rehashing_cannot_change_the_frozen_v5_declaration(
    blueprints: Context, damage: str
) -> None:
    ctx = blueprints
    receipt = await _import(ctx, "file_verify", 5)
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
        if damage == "old_capability":
            blueprint["capability_requirements"][0]["binding_id"] = (
                "gridcrew.m3.file.verify.skill.v2"
            )
        elif damage == "old_duty":
            body["items"][1] = platform_position_templates(version=4)[1].responsibilities[1]
        else:
            blueprint["platform_source"]["checksum"] = "f" * 64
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


async def test_actual_v5_history_cannot_be_rewritten_deleted_or_downgraded(
    blueprints: Context,
) -> None:
    ctx = blueprints
    receipt = await _import(ctx, "file_verify", 5)
    async with ctx.engine.begin() as c:
        query = text("SELECT to_jsonb(v) FROM position_template_versions v WHERE template_id=:id")
        params = {"id": UUID(receipt["template_id"])}
        original = await c.scalar(query, params)
        for statement in (
            M.DOWNGRADE_GUARD,
            "UPDATE position_template_versions SET checksum=repeat('f',64) WHERE template_id=:id",
            "DELETE FROM position_template_versions WHERE template_id=:id",
        ):
            with pytest.raises(DBAPIError) as rejected:
                async with c.begin_nested():
                    if statement == M.DOWNGRADE_GUARD:
                        await c.exec_driver_sql(statement)
                    else:
                        await c.execute(text(statement), params)
            assert getattr(rejected.value.orig, "sqlstate", None) == (
                "23514" if statement == M.DOWNGRADE_GUARD else "55000"
            )
            assert await c.scalar(query, params) == original


@pytest.mark.parametrize("code", [M.OLD_CODE, M.NEW_CODE])
async def test_previous_and_v5_scorers_are_exact_admitted_sources(
    policy_context: Context, code: str
) -> None:
    async with v3_suite_scope(policy_context, code, current_guard=True) as (c, p):
        await _insert_suite(c, p)
        assert await _stored_suite(c, p) is not None


@pytest.mark.parametrize(
    "damage", ["rounds", "hard_gate", "invalid_output", "normal_latency", "model"]
)
async def test_v5_source_adoption_keeps_original_acceptance_gates(
    policy_context: Context, damage: str
) -> None:
    async with v3_suite_scope(policy_context, M.NEW_CODE, damage, current_guard=True) as (c, p):
        with pytest.raises(DBAPIError) as rejected:
            async with c.begin_nested():
                await _insert_suite(c, p)
        assert getattr(rejected.value.orig, "sqlstate", None) == "23514"


async def test_two_function_roundtrip_preserves_history_oids_acls_triggers_and_constraints(
    policy_context: Context,
) -> None:
    async with v3_suite_scope(policy_context, M.OLD_CODE, current_guard=True) as (c, p):
        await _insert_suite(c, p)
        from tests.integration.test_m3_fragment_context_suite_constraints import (
            _use_0109_guard,
            _use_0110_guard,
        )

        await _use_0109_guard(c)
        await _use_0110_guard(c, "gridcrew_validate_position_blueprint")
        latest = import_module("migrations.versions.0109_m3_native_argument_keys")
        await c.exec_driver_sql(
            HELPER.replacement_sql(latest.FUNCTION, latest.updated_body(), latest.original_body())
        )
        before, stored = await _catalog(c), await _stored_suite(c, p)
        # Exercise exact DDL only in this rollback. Earlier API tests retain V5
        # history, whose independent downgrade guard must continue to reject.
        await c.exec_driver_sql(M.unchanged_guards_sql())
        old, new = M.original_bodies(), M.updated_bodies()
        for name in reversed(old):
            await c.exec_driver_sql(HELPER.replacement_sql(name, new[name], old[name]))
        reverted = await _catalog(c)
        assert [r[:-1] for r in reverted[0]] == [r[:-1] for r in before[0]]
        assert reverted[1:] == before[1:]
        assert await _stored_suite(c, p) == stored
        for name in old:
            await c.exec_driver_sql(HELPER.replacement_sql(name, old[name], new[name]))
        assert await _catalog(c) == before
