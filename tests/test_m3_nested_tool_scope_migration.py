"""Offline 0066 boundaries; no model, native Task or PostgreSQL execution proof."""

import io
from importlib import import_module
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config

ROOT = Path(__file__).resolve().parents[1]
MIGRATION = import_module("migrations.versions.0066_m3_nested_tool_scope")
HELPER = import_module("migrations.versions.0062_m3_estimated_decision_graph")


def test_only_the_typed_nested_tool_tenant_path_changes() -> None:
    old, new = MIGRATION.original_bodies(), MIGRATION.updated_bodies()
    assert list(old) == list(new) == [MIGRATION.FUNCTION]
    before, after = old[MIGRATION.FUNCTION], new[MIGRATION.FUNCTION]
    assert before.count(MIGRATION.OLD_TENANT) == after.count(MIGRATION.NEW_TENANT) == 1
    assert after.replace(MIGRATION.NEW_TENANT, MIGRATION.OLD_TENANT) == before
    assert MIGRATION.OLD_TENANT not in after
    assert MIGRATION.down_revision == "0065_m3_readable_artifact_graph"


@pytest.mark.parametrize("downgrade", [False, True])
def test_body_replacement_preserves_all_other_source_checks_and_guards_downgrade_first(
    monkeypatch: pytest.MonkeyPatch, downgrade: bool
) -> None:
    commands: list[str] = []
    monkeypatch.setattr(HELPER, "_execute", commands.append)
    if downgrade:
        MIGRATION.downgrade()
        assert commands.pop(0) == MIGRATION.DOWNGRADE_GUARD
    else:
        MIGRATION.upgrade()
    old, new = MIGRATION.original_bodies(), MIGRATION.updated_bodies()
    before, after = old[MIGRATION.FUNCTION], new[MIGRATION.FUNCTION]
    if downgrade:
        before, after = after, before
    assert commands == [HELPER.replacement_sql(MIGRATION.FUNCTION, before, after)]
    assert "pg_get_functiondef(p.oid),p.prosrc" in commands[0]
    assert "original IS DISTINCT FROM $before$" in commands[0]
    assert "DROP FUNCTION" not in commands[0] and "DISABLE TRIGGER" not in commands[0]


@pytest.mark.parametrize("downgrade", [False, True])
def test_exact_upgrade_and_guarded_downgrade_generate_sql_offline(
    monkeypatch: pytest.MonkeyPatch, downgrade: bool
) -> None:
    monkeypatch.setenv(
        "GRIDCREW_DATABASE_URL", "postgresql+asyncpg://unused:unused@127.0.0.1:1/unused"
    )
    output = io.StringIO()
    config = Config(ROOT / "migrations/alembic.ini")
    config.output_buffer = output
    operation = command.downgrade if downgrade else command.upgrade
    target = (
        MIGRATION.revision + ":" + MIGRATION.down_revision
        if downgrade
        else MIGRATION.down_revision + ":" + MIGRATION.revision
    )
    operation(config, target, sql=True)
    sql = output.getvalue()
    assert sql.count("DO $migration$") == 1
    assert "public." + MIGRATION.FUNCTION + "()" in sql
    assert "CREATE TABLE" not in sql and "DROP TABLE" not in sql
    if downgrade:
        assert sql.index("typed nested Tool history prevents downgrade") < sql.index(
            "DO $migration$"
        )
    else:
        assert MIGRATION.DOWNGRADE_GUARD not in sql


def test_downgrade_refuses_any_existing_typed_nested_tool_history() -> None:
    assert "public.tool_calls WHERE parent_skill_run_id IS NOT NULL" in MIGRATION.DOWNGRADE_GUARD
    assert "USING ERRCODE='23514'" in MIGRATION.DOWNGRADE_GUARD
