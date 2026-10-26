"""Offline 0071 exact pin addition; PostgreSQL behavior is verified separately."""

import io
import re
from importlib import import_module
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from gridcrew_application.evaluation_rules import evaluation_rules

MIGRATION = import_module("migrations.versions.0071_m3_source_shape_suite")
PREVIOUS = import_module("migrations.versions.0070_m3_role_catalog_v2")
HELPER = import_module("migrations.versions.0062_m3_estimated_decision_graph")
ROOT = Path(__file__).resolve().parents[1]


def test_only_the_fifth_exact_usage_source_is_added_to_the_complete_previous_guard() -> None:
    old, new = MIGRATION.original_body(), MIGRATION.updated_body()
    assert MIGRATION.down_revision == PREVIOUS.revision
    assert MIGRATION.FUNCTION == PREVIOUS.FUNCTION_SUITE
    assert old == PREVIOUS.updated_suite_body()
    assert MIGRATION.OLD_CHECK == PREVIOUS.NEW_CHECK
    assert MIGRATION.OLD_CODE == PREVIOUS.NEW_CODE
    assert MIGRATION.NEW_CODE == evaluation_rules(usage_based=True).scoring_code_checksum
    assert MIGRATION.NEW_CODE == (
        "ebc31d309ddede9ea7f19560533d797d66d2346f5542a0a6e7bb8c6bc71c1767"
    )
    assert old.count(MIGRATION.OLD_CHECK) == new.count(MIGRATION.NEW_CHECK) == 1
    assert re.sub(r",\s*'" + MIGRATION.NEW_CODE + "'", "", new) == old
    assert MIGRATION.NEW_CODE not in old and new.count(MIGRATION.NEW_CODE) == 1
    assert new.replace(MIGRATION.NEW_CHECK, MIGRATION.OLD_CHECK) == old
    assert MIGRATION.__file__ is not None
    assert "gridcrew_application" not in Path(MIGRATION.__file__).read_text()


@pytest.mark.parametrize("downgrade", [False, True])
def test_replacement_checks_the_whole_installed_body_without_rebuilding_objects(
    monkeypatch: pytest.MonkeyPatch, downgrade: bool
) -> None:
    statements: list[str] = []
    monkeypatch.setattr(HELPER, "_execute", statements.append)
    if downgrade:
        MIGRATION.downgrade()
        assert statements.pop(0) == MIGRATION.DOWNGRADE_GUARD
    else:
        MIGRATION.upgrade()
    old, new = MIGRATION.original_body(), MIGRATION.updated_body()
    before, after = (new, old) if downgrade else (old, new)
    assert statements == [HELPER.replacement_sql(MIGRATION.FUNCTION, before, after)]
    assert "original IS DISTINCT FROM $before$" in statements[0]
    assert "pg_get_functiondef(p.oid),p.prosrc" in statements[0]
    assert all(
        term not in statements[0].upper()
        for term in ("DROP FUNCTION", "DISABLE TRIGGER", "ALTER TABLE", "GRANT ", "REVOKE ")
    )


def test_any_suite_history_using_the_new_source_blocks_downgrade_before_mutation() -> None:
    guard = MIGRATION.DOWNGRADE_GUARD
    assert "SELECT 1 FROM public.suite_versions" in guard
    assert guard.count(MIGRATION.NEW_CODE) == 1
    assert "scoring_code_checksum" in guard and "USING ERRCODE='23514'" in guard
    assert "->>'profile'" not in guard
    assert all(term not in guard.upper() for term in ("DELETE", "UPDATE", "STATUS", "TENANT_ID"))


@pytest.mark.parametrize("downgrade", [False, True])
def test_real_alembic_offline_emits_one_guarded_replacement_without_business_row_writes(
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
    assert sql.count("DO $migration$") == 1
    assert "public.gridcrew_suite_version_guard()" in sql
    assert all(term not in sql for term in ("CREATE TABLE", "DROP TABLE", "DELETE FROM"))
    if downgrade:
        assert sql.index("source shape suite history prevents downgrade") < sql.index(
            "DO $migration$"
        )
    else:
        assert MIGRATION.DOWNGRADE_GUARD not in sql
