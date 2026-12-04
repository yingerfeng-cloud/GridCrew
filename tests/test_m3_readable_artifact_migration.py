"""Offline 0065 change boundaries; PostgreSQL execution is checked separately."""

import io
from importlib import import_module
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config

ROOT = Path(__file__).resolve().parents[1]
MIGRATION = import_module("migrations.versions.0065_m3_readable_artifact_graph")
HELPER = import_module("migrations.versions.0062_m3_estimated_decision_graph")


def test_only_four_scan_predicates_change_in_three_existing_function_bodies() -> None:
    old, new = MIGRATION.original_bodies(), MIGRATION.updated_bodies()
    assert list(old) == [name for _, name, _ in MIGRATION.SOURCES]
    assert [body.count(MIGRATION.OLD_SCAN) for body in old.values()] == [1, 1, 2]
    assert [body.count(MIGRATION.NEW_SCAN) for body in new.values()] == [1, 1, 2]
    for name in old:
        assert new[name].replace(MIGRATION.NEW_SCAN, MIGRATION.OLD_SCAN) == old[name]
        assert MIGRATION.OLD_SCAN not in new[name]
    assert MIGRATION.down_revision == "0064_m3_qwen38_primary"


@pytest.mark.parametrize("downgrade", [False, True])
def test_exact_body_replacement_and_history_guard_precede_destructive_reversal(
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
    assert len(commands) == 3
    for (name, original), sql in zip(old.items(), commands, strict=True):
        before, after = (new[name], original) if downgrade else (original, new[name])
        assert sql == HELPER.replacement_sql(name, before, after)
        assert "original IS DISTINCT FROM $before$" in sql
        assert "pg_get_functiondef(p.oid),p.prosrc" in sql
        assert "EXECUTE replace(definition," in sql
        assert "DROP FUNCTION" not in sql and "DISABLE TRIGGER" not in sql


@pytest.mark.parametrize("downgrade", [False, True])
def test_upgrade_and_guarded_downgrade_generate_sql_without_a_database(
    monkeypatch: pytest.MonkeyPatch, downgrade: bool
) -> None:
    monkeypatch.setenv(
        "GRIDCREW_DATABASE_URL", "postgresql+asyncpg://unused:unused@127.0.0.1:1/unused"
    )
    config = Config(ROOT / "migrations/alembic.ini")
    output = io.StringIO()
    config.output_buffer = output
    operation = command.downgrade if downgrade else command.upgrade
    revisions = (
        MIGRATION.revision + ":" + MIGRATION.down_revision
        if downgrade
        else MIGRATION.down_revision + ":" + MIGRATION.revision
    )
    operation(config, revisions, sql=True)
    sql = output.getvalue()
    assert sql.count("DO $migration$") == 3
    assert all("public." + name + "()" in sql for _, name, _ in MIGRATION.SOURCES)
    assert "CREATE TABLE" not in sql and "DROP TABLE" not in sql
    if downgrade:
        assert sql.index("unscanned M3 data-read history prevents downgrade") < sql.index(
            "DO $migration$"
        )
    else:
        assert MIGRATION.DOWNGRADE_HISTORY_QUERY not in sql


def test_downgrade_preserves_all_four_new_read_history_paths() -> None:
    query = MIGRATION.DOWNGRADE_HISTORY_QUERY
    for name in (
        "skill_run_results",
        "tool_call_results",
        "document_transport_observations",
        "evidence",
    ):
        assert "FROM public." + name in query
    assert query.count("v.scan_status='not_scanned'") == 4
    assert "e.source_kind='task_agent_delivery_v1'" in query
    assert "'{source,artifact_id}'" in query and "'{output,artifact_id}'" in query
    assert "USING ERRCODE='23514'" in MIGRATION.DOWNGRADE_GUARD
