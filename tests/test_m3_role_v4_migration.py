"""Exact additive role/catalog source SQL; these tests never execute PostgreSQL."""

import io
import json
from importlib import import_module
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from gridcrew_application.evaluation_rules import evaluation_rules
from gridcrew_application.position_blueprints import platform_position_templates, template_blueprint

from scripts.m3_database_support import migration_head

MIGRATION = import_module("migrations.versions.0093_m3_role_boundaries_v4")
HELPER = import_module("migrations.versions.0062_m3_estimated_decision_graph")
ROOT = Path(__file__).resolve().parents[1]


def test_exact_current_role_profiles_and_scorer_keep_all_historical_source_bytes() -> None:
    assert migration_head(ROOT) == "0095_m3_integrity_prompt_suite"
    assert MIGRATION.revision == "0093_m3_role_boundaries_v4"
    assert len(MIGRATION.revision) <= 32 and MIGRATION.down_revision == MIGRATION.SUITE.revision
    assert json.loads(MIGRATION.V4_PROFILES_JSON) == {
        source.key: {
            "name": source.name,
            "items": list(source.responsibilities),
            "blueprint": template_blueprint(source).model_dump(mode="json"),
        }
        for source in platform_position_templates(version=4)
    }
    old, new = MIGRATION.original_template_body(), MIGRATION.updated_template_body()
    added = (
        "    profiles_v4 jsonb := $profilesv4$"
        + MIGRATION.V4_PROFILES_JSON
        + "$profilesv4$::jsonb;\n"
    )
    assert (
        new.replace(added, "", 1).replace(MIGRATION.NEW_SELECTION, MIGRATION.OLD_SELECTION, 1)
        == old
    )
    assert old == MIGRATION.ROLES.updated_body()
    assert MIGRATION.ROLES.V3_PROFILES_JSON in new
    for version in (1, 2, 3, 4):
        assert all(
            source.checksum in new for source in platform_position_templates(version=version)
        )
    assert MIGRATION.NEW_CODE == "87fb672f7fd3ca14516ee09d7d02053dbb26010d8c8a9fcf1ddef85edf896698"
    current = import_module("migrations.versions.0095_m3_integrity_prompt_suite")
    assert current.NEW_CODE == evaluation_rules(usage_based=True).scoring_code_checksum
    before, after = MIGRATION.original_suite_body(), MIGRATION.updated_suite_body()
    assert before == MIGRATION.SUITE.updated_body()
    assert after.count(MIGRATION.NEW_CODE) == 2
    assert (
        after.replace(MIGRATION.NEW_CHECK, MIGRATION.OLD_CHECK, 1).replace(
            MIGRATION.NEW_PRIOR_CHECK, MIGRATION.OLD_PRIOR_CHECK, 1
        )
        == before
    )
    assert " AND " in MIGRATION.NEW_PRIOR_CHECK
    assert "gridcrew.m3.synthetic.requests.v3" in after


@pytest.mark.parametrize("down", [False, True])
def test_whole_source_replacements_keep_identities_and_check_history_first(
    monkeypatch: pytest.MonkeyPatch, down: bool
) -> None:
    statements: list[str] = []
    monkeypatch.setattr(HELPER, "_execute", statements.append)
    (MIGRATION.downgrade if down else MIGRATION.upgrade)()
    if down:
        assert statements.pop(0) == MIGRATION.DOWNGRADE_GUARD
    assert statements.pop(0) == MIGRATION.SUITE.unchanged_guards_sql()
    old, new = MIGRATION.original_bodies(), MIGRATION.updated_bodies()
    assert set(old) == set(new) == {MIGRATION.FUNCTION_TEMPLATE, MIGRATION.FUNCTION_SUITE}
    expected = [
        HELPER.replacement_sql(
            name, new[name] if down else old[name], old[name] if down else new[name]
        )
        for name in (reversed(old) if down else old)
    ]
    assert statements == expected
    assert all("original IS DISTINCT FROM $before$" in sql for sql in statements)
    assert all("pg_get_functiondef(p.oid),p.prosrc" in sql for sql in statements)
    assert all("DROP FUNCTION" not in sql and "DISABLE TRIGGER" not in sql for sql in statements)
    guard = MIGRATION.DOWNGRADE_GUARD
    assert "position_template_versions" in guard and "suite_versions" in guard
    assert "platform_source,version}'='4'" in guard and MIGRATION.NEW_CODE in guard
    assert all(word not in guard.upper() for word in ("DELETE", "UPDATE", "STATUS", "TENANT_ID"))


@pytest.mark.parametrize("down", [False, True])
def test_alembic_offline_emits_exact_two_function_replacements_and_no_row_updates(
    monkeypatch: pytest.MonkeyPatch, down: bool
) -> None:
    monkeypatch.setenv(
        "GRIDCREW_DATABASE_URL", "postgresql+asyncpg://unused:unused@127.0.0.1:1/unused"
    )
    stream = io.StringIO()
    config = Config(ROOT / "migrations/alembic.ini")
    config.output_buffer = stream
    target = (
        MIGRATION.revision + ":" + MIGRATION.down_revision
        if down
        else MIGRATION.down_revision + ":" + MIGRATION.revision
    )
    (command.downgrade if down else command.upgrade)(config, target, sql=True)
    sql = stream.getvalue()
    assert sql.count("DO $migration$") == 2
    assert all(f"public.{name}()" in sql for name in MIGRATION.original_bodies())
    assert all(word not in sql for word in ("CREATE TABLE", "DROP TABLE", "DELETE FROM"))
    if down:
        assert sql.index("role v4 history prevents downgrade") < sql.index("DO $migration$")


@pytest.mark.parametrize("damage", ["declaration", "selection", "suite"])
def test_changed_historical_function_source_is_rejected(
    monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    if damage == "suite":
        original = MIGRATION.SUITE.updated_body()
        monkeypatch.setattr(
            MIGRATION.SUITE, "updated_body", lambda: original.replace(MIGRATION.OLD_CHECK, "")
        )
        with pytest.raises(ValueError, match="Unexpected complete"):
            MIGRATION.updated_suite_body()
    else:
        original = MIGRATION.ROLES.updated_body()
        marker = MIGRATION.DECLARATION if damage == "declaration" else MIGRATION.OLD_SELECTION
        monkeypatch.setattr(MIGRATION.ROLES, "updated_body", lambda: original.replace(marker, ""))
        with pytest.raises(ValueError, match="Unexpected complete"):
            MIGRATION.updated_template_body()
