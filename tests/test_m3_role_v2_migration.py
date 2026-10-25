"""Exact 0070 role/catalog expansion; PostgreSQL behavior has independent tests."""

import io
import json
import re
from importlib import import_module
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from gridcrew_application.evaluation_rules import evaluation_rules
from gridcrew_application.position_blueprints import platform_position_templates, template_blueprint

MIGRATION = import_module("migrations.versions.0070_m3_role_catalog_v2")
PREVIOUS = import_module("migrations.versions.0069_m3_fragment_context_suite")
HELPER = import_module("migrations.versions.0062_m3_estimated_decision_graph")
ROOT = Path(__file__).resolve().parents[1]


def test_exact_v2_profiles_are_frozen_literals_and_keep_all_original_v1_profiles() -> None:
    assert MIGRATION.down_revision == PREVIOUS.revision
    assert json.loads(MIGRATION.V2_PROFILES_JSON) == {
        source.key: {
            "name": source.name,
            "items": list(source.responsibilities),
            "blueprint": template_blueprint(source).model_dump(mode="json"),
        }
        for source in platform_position_templates(version=2)
    }
    old, new = MIGRATION.original_template_body(), MIGRATION.updated_template_body()
    historical = import_module("migrations.versions.0022_m3_position_blueprints")
    original_profiles = historical.TEMPLATE_PROFILE_GUARD.split("$profiles$")[1]
    assert original_profiles in old and original_profiles in new
    assert all(
        source.checksum in new
        for version in (1, 2)
        for source in platform_position_templates(version=version)
    )
    for required in (
        "platform template differs from controlled source",
        "platform template checksum mismatch",
        "legacy template cannot claim M3 provenance",
        "unsupported template profile",
    ):
        assert required in old and required in new
    assert MIGRATION.__file__ is not None
    code = Path(MIGRATION.__file__).read_text()
    assert "gridcrew_application" not in code


def test_suite_only_adds_the_exact_current_source_and_preserves_historical_pins() -> None:
    old, new = MIGRATION.original_suite_body(), MIGRATION.updated_suite_body()
    assert old == PREVIOUS.updated_body()
    assert MIGRATION.OLD_CODE == PREVIOUS.NEW_CODE
    assert MIGRATION.NEW_CODE == evaluation_rules(usage_based=True).scoring_code_checksum
    assert MIGRATION.NEW_CODE != MIGRATION.OLD_CODE
    assert new.count(MIGRATION.NEW_CODE) == 1
    assert re.sub(r",\s*'" + MIGRATION.NEW_CODE + "'", "", new) == old


@pytest.mark.parametrize("downgrade", [False, True])
def test_whole_body_checks_are_ordered_and_keep_both_function_identities(
    monkeypatch: pytest.MonkeyPatch, downgrade: bool
) -> None:
    statements: list[str] = []
    monkeypatch.setattr(HELPER, "_execute", statements.append)
    old, new = MIGRATION.original_bodies(), MIGRATION.updated_bodies()
    assert set(old) == set(new) == {MIGRATION.FUNCTION_TEMPLATE, MIGRATION.FUNCTION_SUITE}
    if downgrade:
        MIGRATION.downgrade()
        assert statements.pop(0) == MIGRATION.DOWNGRADE_GUARD
        expected = [HELPER.replacement_sql(name, new[name], old[name]) for name in reversed(old)]
    else:
        MIGRATION.upgrade()
        expected = [HELPER.replacement_sql(name, old[name], new[name]) for name in old]
    assert statements == expected
    assert all("original IS DISTINCT FROM $before$" in sql for sql in statements)
    assert all("DROP FUNCTION" not in sql and "DISABLE TRIGGER" not in sql for sql in statements)


def test_all_v2_template_and_new_suite_history_block_downgrade_without_mutation() -> None:
    guard = MIGRATION.DOWNGRADE_GUARD
    assert "public.position_template_versions" in guard and "platform_source" in guard
    assert "public.suite_versions" in guard and MIGRATION.NEW_CODE in guard
    assert all(term not in guard.upper() for term in ("DELETE", "UPDATE", "STATUS", "TENANT_ID"))
    assert "23514" in guard
    assert "->>'profile'" not in guard


@pytest.mark.parametrize("downgrade", [False, True])
def test_alembic_offline_emits_two_guarded_replacements_without_rebuilding_tables(
    monkeypatch: pytest.MonkeyPatch, downgrade: bool
) -> None:
    monkeypatch.setenv(
        "GRIDCREW_DATABASE_URL", "postgresql+asyncpg://unused:unused@127.0.0.1:1/unused"
    )
    stream = io.StringIO()
    config = Config(ROOT / "migrations/alembic.ini")
    config.output_buffer = stream
    target = (
        MIGRATION.revision + ":" + MIGRATION.down_revision
        if downgrade
        else MIGRATION.down_revision + ":" + MIGRATION.revision
    )
    (command.downgrade if downgrade else command.upgrade)(config, target, sql=True)
    sql = stream.getvalue()
    assert sql.count("DO $migration$") == 2
    assert all(name in sql for name in (MIGRATION.FUNCTION_TEMPLATE, MIGRATION.FUNCTION_SUITE))
    assert all(word not in sql for word in ("CREATE TABLE", "DROP TABLE", "DELETE FROM"))
    if downgrade:
        assert sql.index("public.position_template_versions") < sql.index("DO $migration$")
        assert sql.index("public.suite_versions") < sql.index("DO $migration$")
