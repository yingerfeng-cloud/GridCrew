"""Offline 0069 exact suite-pin change; real PostgreSQL guards have separate tests."""

import io
from importlib import import_module
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from gridcrew_application.evaluation_rules import evaluation_rules

MIGRATION = import_module("migrations.versions.0069_m3_fragment_context_suite")
PREVIOUS = import_module("migrations.versions.0063_m3_guided_prompt_suite")
HELPER = import_module("migrations.versions.0062_m3_estimated_decision_graph")
ROOT = Path(__file__).resolve().parents[1]
EARLIEST_USAGE_CODE = "d02c0020fcd332394c2ddde873889b7368faf0eb7989698c6a5e2d7c507dca0d"
LEGACY_CODE = "b8557f81b42451ae6f11e1b923705621a33f44021e9bb3487bcd5d692176ecb7"


def test_only_the_third_exact_usage_scoring_checksum_changes_in_the_installed_function() -> None:
    old, new = MIGRATION.original_body(), MIGRATION.updated_body()
    assert MIGRATION.down_revision == "0068_m3_publication_environment"
    assert MIGRATION.FUNCTION == "gridcrew_suite_version_guard"
    assert old == PREVIOUS.original_body().replace(PREVIOUS.OLD_CHECK, PREVIOUS.NEW_CHECK)
    assert old.count(MIGRATION.OLD_CHECK) == new.count(MIGRATION.NEW_CHECK) == 1
    assert new.replace(MIGRATION.NEW_CHECK, MIGRATION.OLD_CHECK) == old
    assert MIGRATION.OLD_CODE == PREVIOUS.NEW_CODE
    assert MIGRATION.NEW_CODE == evaluation_rules(usage_based=True).scoring_code_checksum
    assert LEGACY_CODE in old and LEGACY_CODE in new
    assert all(code in MIGRATION.NEW_CHECK for code in (EARLIEST_USAGE_CODE, MIGRATION.OLD_CODE))
    assert MIGRATION.NEW_CHECK.count(MIGRATION.NEW_CODE) == 1
    assert MIGRATION.NEW_CODE not in old


@pytest.mark.parametrize("downgrade", [False, True])
def test_exact_whole_body_replacement_preserves_objects_and_checks_history_before_downgrade(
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
    assert "DROP FUNCTION" not in statements[0] and "DISABLE TRIGGER" not in statements[0]


def test_downgrade_guard_covers_all_new_suite_history_without_delete_or_status_filter() -> None:
    guard = MIGRATION.DOWNGRADE_GUARD
    assert "SELECT 1 FROM public.suite_versions" in guard
    assert guard.count(MIGRATION.NEW_CODE) == 1
    assert "scoring_code_checksum" in guard
    assert "USING ERRCODE='23514'" in guard
    assert all(word not in guard.upper() for word in ("DELETE", "UPDATE", "STATUS", "TENANT_ID"))
    # Rules profile cannot hide a row carrying this new source pin from the guard.
    assert "->>'profile'" not in guard


@pytest.mark.parametrize("downgrade", [False, True])
def test_real_alembic_offline_upgrade_and_guarded_downgrade_emit_the_exact_small_change(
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
    assert all(word not in sql for word in ("CREATE TABLE", "DROP TABLE", "DELETE FROM"))
    if downgrade:
        assert sql.index("fragment context suite history prevents downgrade") < sql.index(
            "DO $migration$"
        )
    else:
        assert MIGRATION.DOWNGRADE_GUARD not in sql
