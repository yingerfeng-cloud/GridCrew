"""Native V3 role provenance, immutable history and exact function replacement checks."""

import asyncio
import copy
import json
from importlib import import_module
from uuid import UUID

import pytest
from gridcrew_application.position_blueprints import platform_position_templates
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

from tests.integration.test_m3_assembly_draft_api import drafts as drafts
from tests.integration.test_m3_fragment_context_suite_constraints import _use_0107_guard
from tests.integration.test_m3_position_blueprints import blueprints as blueprints
from tests.integration.test_m3_registry_api import Context
from tests.integration.test_m3_registry_api import context as context
from tests.integration.test_m3_registry_migrations import M3_HEAD, migrate, owned_url
from tests.integration.test_m3_role_v2_constraints import _import
from tests.integration.test_m3_runtime_policy_api import policy_context as policy_context

pytestmark = pytest.mark.integration
MIGRATION = import_module("migrations.versions.0073_m3_file_structure_roles")
HELPER = import_module("migrations.versions.0062_m3_estimated_decision_graph")


@pytest.mark.parametrize("key", ["source_cite", "file_verify", "delivery_review"])
async def test_each_v3_template_import_pins_structure_capability_and_keeps_authority_boundaries(
    blueprints: Context, key: str
) -> None:
    ctx = blueprints
    receipt = await _import(ctx, key, 3)
    source = next(s for s in platform_position_templates(version=3) if s.key == key)
    assert receipt["platform_source"] == {
        "key": key,
        "version": 3,
        "checksum": source.checksum,
    }
    async with ctx.engine.connect() as c:
        body = await c.scalar(
            text("SELECT responsibilities FROM position_template_versions WHERE template_id=:id"),
            {"id": UUID(receipt["template_id"])},
        )
        blueprint = body["assembly"]
        assert body["items"] == list(source.responsibilities)
        assert blueprint["grants_permissions"] is False
        assert blueprint["maximum_normal_autonomy"] == 2
        assert blueprint["isolated_write_requires_approval"] is True
        required = {r["binding_id"] for r in blueprint["capability_requirements"] if r["required"]}
        assert "gridcrew.m3.file.verify.skill.v2" in required
        assert "gridcrew.m3.file.verify.skill.v1" not in required
        assert ("gridcrew.m3.document.cite.skill.v1" in required) == (key != "file_verify")
        facts = next(
            r
            for r in blueprint["capability_requirements"]
            if r["binding_id"] == "gridcrew.m3.document.facts.skill.v1"
        )
        assert facts["required"] is False


@pytest.mark.parametrize("damage", ["old_binding", "old_source", "count_duty", "unknown_version"])
async def test_native_guard_rejects_rehashed_v3_profile_drift(
    blueprints: Context, damage: str
) -> None:
    ctx = blueprints
    receipt = await _import(ctx, version=3)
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
        if damage == "old_binding":
            blueprint["capability_requirements"][0]["binding_id"] = (
                "gridcrew.m3.file.verify.skill.v1"
            )
        elif damage == "old_source":
            previous = next(
                s for s in platform_position_templates(version=2) if s.key == "file_verify"
            )
            blueprint["platform_source"] = {
                "key": previous.key,
                "version": 2,
                "checksum": previous.checksum,
            }
        elif damage == "count_duty":
            body["items"].pop()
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


async def test_any_v3_history_blocks_downgrade_and_remains_immutable(blueprints: Context) -> None:
    ctx = blueprints
    receipt = await _import(ctx, version=3)
    params = {"id": UUID(receipt["template_id"])}
    async with ctx.engine.begin() as c:
        query = text("SELECT to_jsonb(v) FROM position_template_versions v WHERE template_id=:id")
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


async def test_whole_body_replacement_keeps_function_owner_oid_acl_and_trigger() -> None:
    url = owned_url()
    await asyncio.to_thread(migrate, url, M3_HEAD)
    engine = create_async_engine(url)
    try:
        async with engine.connect() as c:
            catalog = text(
                "SELECT oid::bigint,proowner::bigint,prolang::bigint,prosecdef,proleakproof,"
                "provolatile,proparallel,proconfig,proacl::text,prosrc FROM pg_proc "
                "WHERE oid='public.gridcrew_validate_position_blueprint()'::regprocedure"
            )
            trigger = text(
                "SELECT oid,tgname,tgfoid,tgtype,tgenabled,tgdeferrable,tginitdeferred "
                "FROM pg_trigger WHERE "
                "tgfoid='public.gridcrew_validate_position_blueprint()'::regprocedure ORDER BY oid"
            )
            current_head_original = (await c.execute(catalog)).one()
            await _use_0107_guard(c, "gridcrew_validate_position_blueprint")
            role4 = import_module("migrations.versions.0093_m3_role_boundaries_v4")
            await c.exec_driver_sql(
                HELPER.replacement_sql(
                    role4.FUNCTION_TEMPLATE,
                    role4.updated_template_body(),
                    role4.original_template_body(),
                )
            )
            original = (await c.execute(catalog)).one()
            triggers = (await c.execute(trigger)).all()
            old, new = MIGRATION.original_body(), MIGRATION.updated_body()
            assert original.prosrc == new and len(triggers) == 1
            with pytest.raises(DBAPIError, match="Unexpected original"):
                async with c.begin_nested():
                    await c.exec_driver_sql(HELPER.replacement_sql(MIGRATION.FUNCTION, old, new))
            assert (await c.execute(catalog)).one() == original
            await c.exec_driver_sql(HELPER.replacement_sql(MIGRATION.FUNCTION, new, old))
            reverted = (await c.execute(catalog)).one()
            assert reverted[:-1] == original[:-1] and reverted.prosrc == old
            assert (await c.execute(trigger)).all() == triggers
            await c.exec_driver_sql(HELPER.replacement_sql(MIGRATION.FUNCTION, old, new))
            assert (await c.execute(catalog)).one() == original
            assert (await c.execute(trigger)).all() == triggers
            await c.rollback()
            assert (await c.execute(catalog)).one() == current_head_original
    finally:
        await engine.dispose()
