"""Real role API/SQL and exact suite guard checks; never whole-Run or model proof."""

from __future__ import annotations

import asyncio
import copy
import json
from importlib import import_module
from typing import Any
from uuid import UUID, uuid4

import pytest
from gridcrew_application.position_blueprints import platform_position_templates
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

from tests.integration.test_m3_assembly_draft_api import drafts as drafts
from tests.integration.test_m3_fragment_context_suite_constraints import (
    EARLIEST_USAGE_CODE,
    LEGACY_CODE,
    _insert_suite,
    _suite_statement_scope,
    _use_0074_guard,
    _use_0107_guard,
)
from tests.integration.test_m3_position_blueprints import blueprints as blueprints
from tests.integration.test_m3_registry_api import Context
from tests.integration.test_m3_registry_api import context as context
from tests.integration.test_m3_registry_migrations import M3_HEAD, migrate, owned_url
from tests.integration.test_m3_runtime_policy_api import policy_context as policy_context

pytestmark = pytest.mark.integration
MIGRATION = import_module("migrations.versions.0070_m3_role_catalog_v2")
HELPER = import_module("migrations.versions.0062_m3_estimated_decision_graph")


async def _import(ctx: Context, key: str = "file_verify", version: int = 2) -> dict[str, Any]:
    source = next(t for t in platform_position_templates(version=version) if t.key == key)
    payload = {
        "source": {k: source.model_dump(mode="json")[k] for k in ("key", "version", "checksum")},
        "business_key": "role-version." + uuid4().hex,
        "reason": "Real immutable role source regression",
    }
    headers = {"Idempotency-Key": uuid4().hex}
    response = await ctx.client.post(
        "/api/v1/position-templates/platform-imports", json=payload, headers=headers
    )
    assert response.status_code == 201, response.text
    repeated = await ctx.client.post(
        "/api/v1/position-templates/platform-imports", json=payload, headers=headers
    )
    assert repeated.status_code == 201 and repeated.json() == response.json()
    result = response.json()
    assert isinstance(result, dict)
    return result


@pytest.mark.parametrize("version", [1, 2])
@pytest.mark.parametrize("key", ["source_cite", "file_verify", "delivery_review"])
async def test_real_api_import_preserves_each_exact_role_version(
    blueprints: Context, key: str, version: int
) -> None:
    ctx = blueprints
    sources = await ctx.client.get("/api/v1/platform-position-templates")
    assert sources.status_code == 200
    assert {(v["key"], v["version"]) for v in sources.json()["items"]} == {
        (role, number)
        for role in ("source_cite", "file_verify", "delivery_review")
        for number in (1, 2, 3, 4, 5, 6)
    }
    receipt = await _import(ctx, key, version)
    expected = next(v for v in platform_position_templates(version=version) if v.key == key)
    assert receipt["platform_source"] == {
        "key": key,
        "version": version,
        "checksum": expected.checksum,
    }
    # Tenant object version stays 1; platform source version is separately explicit.
    assert receipt["version"] == 1
    async with ctx.engine.connect() as connection:
        row = (
            await connection.execute(
                text(
                    "SELECT name,responsibilities,checksum FROM position_template_versions "
                    "WHERE tenant_id=:tenant AND template_id=:template AND version=1"
                ),
                {"tenant": ctx.ids["tenant"], "template": UUID(receipt["template_id"])},
            )
        ).one()
        assert row.name == expected.name and row.checksum == receipt["checksum"]
        assert row.responsibilities["items"] == list(expected.responsibilities)
        blueprint = row.responsibilities["assembly"]
        assert blueprint["platform_source"] == receipt["platform_source"]
        assert blueprint["grants_permissions"] is False
        assert blueprint["maximum_normal_autonomy"] == 2
        assert blueprint["isolated_write_requires_approval"] is True


@pytest.mark.parametrize(
    "damage",
    [
        "version_mix",
        "checksum_mix",
        "unknown_version",
        "source_key",
        "removed_boundary",
        "changed_boundary",
        "core_duty",
        "escalation",
        "permission",
        "autonomy",
        "approval",
        "required_skill",
        "optional_fact_required",
        "classification",
    ],
)
async def test_native_role_guard_rejects_rehashed_but_unauthorized_blueprints(
    blueprints: Context, damage: str
) -> None:
    ctx = blueprints
    receipt = await _import(ctx)
    async with ctx.engine.begin() as connection:
        row = (
            await connection.execute(
                text(
                    "SELECT name,responsibilities FROM position_template_versions "
                    "WHERE tenant_id=:tenant AND template_id=:template AND version=1"
                ),
                {"tenant": ctx.ids["tenant"], "template": UUID(receipt["template_id"])},
            )
        ).one()
        body = copy.deepcopy(row.responsibilities)
        blueprint = body["assembly"]
        if damage == "version_mix":
            blueprint["platform_source"]["version"] = 1
        elif damage == "checksum_mix":
            blueprint["platform_source"]["checksum"] = next(
                v.checksum for v in platform_position_templates() if v.key == "file_verify"
            )
        elif damage == "unknown_version":
            blueprint["platform_source"]["version"] = 4
        elif damage == "source_key":
            blueprint["platform_source"]["key"] = "source_cite"
        elif damage == "removed_boundary":
            blueprint["prohibited_goals"].pop(0)
        elif damage == "changed_boundary":
            blueprint["prohibited_goals"][0] = "Model text can replace verification"
        elif damage == "core_duty":
            body["items"][0] = "Independent unrelated role"
        elif damage == "escalation":
            blueprint["escalation_rules"] = []
        elif damage == "permission":
            blueprint["grants_permissions"] = True
        elif damage == "autonomy":
            blueprint["maximum_normal_autonomy"] = 3
        elif damage == "approval":
            blueprint["isolated_write_requires_approval"] = False
        elif damage == "classification":
            blueprint["data_classification"] = "real_sensitive"
        else:
            requirement = next(
                r
                for r in blueprint["capability_requirements"]
                if r["binding_id"]
                == (
                    "gridcrew.m3.file.verify.skill.v1"
                    if damage == "required_skill"
                    else "gridcrew.m3.document.facts.skill.v1"
                )
            )
            requirement["required"] = damage == "optional_fact_required"
        digest = payload_checksum(
            {
                "schema_version": 2,
                "name": row.name,
                "responsibilities": body["items"],
                "blueprint": blueprint,
            }
        )
        with pytest.raises(DBAPIError, match="platform template differs") as rejected:
            async with connection.begin_nested():
                await connection.execute(
                    text(
                        "INSERT INTO position_template_versions "
                        "(tenant_id,template_id,version,name,responsibilities,"
                        "schema_version,checksum,created_by) "
                        "VALUES (:tenant,:template,2,:name,CAST(:body AS jsonb),2,:checksum,:owner)"
                    ),
                    {
                        "tenant": ctx.ids["tenant"],
                        "template": UUID(receipt["template_id"]),
                        "name": row.name,
                        "body": json.dumps(body),
                        "checksum": digest,
                        "owner": ctx.ids["owner"],
                    },
                )
        assert getattr(rejected.value.orig, "sqlstate", None) == "23514"


async def test_actual_v2_template_history_blocks_downgrade_and_is_immutable(
    blueprints: Context,
) -> None:
    ctx = blueprints
    receipt = await _import(ctx)
    params = {"tenant": ctx.ids["tenant"], "template": UUID(receipt["template_id"])}
    async with ctx.engine.begin() as connection:
        query = text(
            "SELECT to_jsonb(v) FROM position_template_versions v "
            "WHERE tenant_id=:tenant AND template_id=:template AND version=1"
        )
        original = await connection.scalar(query, params)
        for statement in (
            MIGRATION.TEMPLATE_DOWNGRADE_GUARD,
            "DELETE FROM position_template_versions "
            "WHERE tenant_id=:tenant AND template_id=:template",
            "UPDATE position_template_versions SET checksum=repeat('f',64) "
            "WHERE tenant_id=:tenant AND template_id=:template",
            MIGRATION.TEMPLATE_DOWNGRADE_GUARD,
        ):
            with pytest.raises(DBAPIError) as rejected:
                async with connection.begin_nested():
                    if statement == MIGRATION.TEMPLATE_DOWNGRADE_GUARD:
                        await connection.exec_driver_sql(statement)
                    else:
                        await connection.execute(text(statement), params)
            expected_state = "23514" if statement == MIGRATION.TEMPLATE_DOWNGRADE_GUARD else "55000"
            assert getattr(rejected.value.orig, "sqlstate", None) == expected_state
            assert await connection.scalar(query, params) == original


@pytest.mark.parametrize(
    "usage_based,code,accepted",
    [
        (True, MIGRATION.NEW_CODE, True),
        (False, MIGRATION.NEW_CODE, False),
        (True, MIGRATION.OLD_CODE, True),
        (True, EARLIEST_USAGE_CODE, True),
        (False, LEGACY_CODE, True),
        (True, "f" * 64, False),
    ],
)
async def test_new_suite_code_requires_exact_estimated_model_without_losing_old_pins(
    policy_context: Context, usage_based: bool, code: str, accepted: bool
) -> None:
    async with _suite_statement_scope(policy_context, usage_based=usage_based, code=code) as (c, p):
        if accepted:
            await _insert_suite(c, p)
        else:
            with pytest.raises(DBAPIError, match="suite identity, rules or exact policy/dataset"):
                async with c.begin_nested():
                    await _insert_suite(c, p)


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
        "missing_code",
        "missing_profile",
        "model",
        "dataset",
    ],
)
async def test_new_suite_preserves_every_threshold_and_exact_parent(
    policy_context: Context, damage: str
) -> None:
    async with _suite_statement_scope(
        policy_context, usage_based=True, code=MIGRATION.NEW_CODE, damage=damage
    ) as (c, p):
        with pytest.raises(DBAPIError, match="suite identity, rules or exact policy/dataset"):
            async with c.begin_nested():
                await _insert_suite(c, p)


async def test_actual_new_suite_history_guard_is_independent_and_immutable(
    policy_context: Context,
) -> None:
    # Explicit rollback fixture: no deferred twenty-source graph or completed Run is claimed.
    async with _suite_statement_scope(
        policy_context, usage_based=True, code=MIGRATION.NEW_CODE
    ) as (c, p):
        await _insert_suite(c, p)
        query = text(
            "SELECT to_jsonb(v) FROM suite_versions v WHERE tenant_id=:tenant AND suite_id=:suite"
        )
        original = await c.scalar(query, p)
        for statement in (
            MIGRATION.SUITE_DOWNGRADE_GUARD,
            "DELETE FROM suite_versions WHERE tenant_id=:tenant AND suite_id=:suite",
            "UPDATE suite_versions SET checksum=repeat('f',64) "
            "WHERE tenant_id=:tenant AND suite_id=:suite",
            MIGRATION.SUITE_DOWNGRADE_GUARD,
        ):
            with pytest.raises(DBAPIError) as rejected:
                async with c.begin_nested():
                    if statement == MIGRATION.SUITE_DOWNGRADE_GUARD:
                        await c.exec_driver_sql(statement)
                    else:
                        await c.execute(text(statement), p)
            assert getattr(rejected.value.orig, "sqlstate", None) == "23514"
            assert await c.scalar(query, p) == original


async def test_0070_whole_body_replacements_keep_both_functions_and_triggers() -> None:
    """Exercise DDL inside a rollback only; no downgrade of persisted history occurs."""
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as c:
            catalog = text(
                "SELECT proname,oid::bigint,proowner::bigint,prolang::bigint,prosecdef,"
                "proleakproof,provolatile,proparallel,proconfig,proacl::text,prosrc "
                "FROM pg_proc WHERE oid IN ('public.gridcrew_suite_version_guard()'::regprocedure,"
                "'public.gridcrew_validate_position_blueprint()'::regprocedure) ORDER BY proname"
            )
            triggers = text(
                "SELECT oid,tgname,tgfoid,tgtype,tgenabled,tgdeferrable,tginitdeferred "
                "FROM pg_trigger WHERE tgfoid IN "
                "('public.gridcrew_suite_version_guard()'::regprocedure,"
                "'public.gridcrew_validate_position_blueprint()'::regprocedure) ORDER BY oid"
            )
            current_head_original = (await c.execute(catalog)).all()
            await _use_0107_guard(c, "gridcrew_validate_position_blueprint")
            role4 = import_module("migrations.versions.0093_m3_role_boundaries_v4")
            await c.exec_driver_sql(
                HELPER.replacement_sql(
                    role4.FUNCTION_TEMPLATE,
                    role4.updated_template_body(),
                    role4.original_template_body(),
                )
            )
            await _use_0074_guard(c)
            original, trigger_rows = (
                (await c.execute(catalog)).all(),
                (await c.execute(triggers)).all(),
            )
            assert len(original) == len(trigger_rows) == 2
            old, new = MIGRATION.original_bodies(), MIGRATION.updated_bodies()
            latest = import_module("migrations.versions.0071_m3_source_shape_suite")
            head = import_module("migrations.versions.0072_m3_observer_source_suite")
            roles = import_module("migrations.versions.0073_m3_file_structure_roles")
            typed = import_module("migrations.versions.0074_m3_typed_structure_suite")
            assert head.original_body() == latest.updated_body()
            assert roles.original_body() == new[roles.FUNCTION]
            assert {row.proname: row.prosrc for row in original} == {
                **new,
                head.FUNCTION: typed.updated_body(),
                roles.FUNCTION: roles.updated_body(),
            }
            await c.exec_driver_sql(
                HELPER.replacement_sql(roles.FUNCTION, roles.updated_body(), roles.original_body())
            )
            assert typed.original_body() == head.updated_body()
            await c.exec_driver_sql(
                HELPER.replacement_sql(typed.FUNCTION, typed.updated_body(), typed.original_body())
            )
            await c.exec_driver_sql(
                HELPER.replacement_sql(head.FUNCTION, head.updated_body(), head.original_body())
            )
            await c.exec_driver_sql(
                HELPER.replacement_sql(
                    latest.FUNCTION, latest.updated_body(), latest.original_body()
                )
            )
            historical = (await c.execute(catalog)).all()
            assert [row[:-1] for row in historical] == [row[:-1] for row in original]
            assert {row.proname: row.prosrc for row in historical} == new
            for name in reversed(old):
                await c.exec_driver_sql(HELPER.replacement_sql(name, new[name], old[name]))
            reverted = (await c.execute(catalog)).all()
            assert [row[:-1] for row in reverted] == [row[:-1] for row in original]
            assert {row.proname: row.prosrc for row in reverted} == old
            assert (await c.execute(triggers)).all() == trigger_rows
            for name in old:
                await c.exec_driver_sql(HELPER.replacement_sql(name, old[name], new[name]))
            assert (await c.execute(catalog)).all() == historical
            for name in old:
                with pytest.raises(DBAPIError, match="Unexpected original"):
                    async with c.begin_nested():
                        await c.exec_driver_sql(HELPER.replacement_sql(name, old[name], new[name]))
            assert (await c.execute(catalog)).all() == historical
            assert (await c.execute(triggers)).all() == trigger_rows
            await c.rollback()
            assert (await c.execute(catalog)).all() == current_head_original
    finally:
        await engine.dispose()
