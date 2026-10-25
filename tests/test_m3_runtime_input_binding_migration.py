"""Offline 0067 source/compatibility checks, not PostgreSQL or evaluation execution."""

import io
import json
from importlib import import_module
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from gridcrew_application.evaluation_runtime_bindings import (
    S09_RUNTIME_BINDING_CASES,
    S09_SOURCE_CHECKSUM,
    runtime_binding_pin,
)

MIGRATION = import_module("migrations.versions.0067_m3_runtime_input_bindings")
HELPER = import_module("migrations.versions.0062_m3_estimated_decision_graph")
BASE = import_module("migrations.versions.0036_m3_evaluation_case_tasks")
HUMAN = import_module("migrations.versions.0058_m3_evaluation_human_inputs")
ROOT = Path(__file__).resolve().parents[1]


def test_only_optional_pin_and_three_fixed_source_resolutions_change() -> None:
    old, new = MIGRATION.original_body(), MIGRATION.updated_body()
    restored = (
        new.replace(MIGRATION.PROFILE_GUARD, "")
        .replace(MIGRATION.NEW_SOURCE, MIGRATION.OLD_SOURCE)
        .replace(MIGRATION.NEW_PIN_CHECK, MIGRATION.OLD_PIN_CHECK)
    )
    assert restored == old
    assert old.count(HUMAN.NEW_MANIFEST) == 1 and HUMAN.OLD_MANIFEST not in old
    assert new.count(MIGRATION.PROFILE_GUARD) == new.count(MIGRATION.NEW_SOURCE) == 1
    assert new.count(MIGRATION.NEW_PIN_CHECK) == 1
    assert "jsonb_array_length(r.snapshot->'cases') IS DISTINCT FROM 60" in new
    assert "(r.tenant_id,r.id))<>180" in new
    assert "gridcrew_evaluation_task_manifest(r.snapshot,c,expected_refs" in new
    assert MIGRATION.down_revision == "0066_m3_nested_tool_scope"


def test_sql_profile_and_source_literals_match_the_server_frozen_contract() -> None:
    assert json.loads(MIGRATION.PROFILE_PIN) == runtime_binding_pin().model_dump(mode="json")
    assert MIGRATION.SOURCE_CHECKSUM == S09_SOURCE_CHECKSUM
    assert set(MIGRATION.PUBLICATION_CASES.replace("'", "").split(",")) == set(
        S09_RUNTIME_BINDING_CASES
    )
    assert json.loads(MIGRATION.FIXED_SOURCE) == [
        {"fixture_key": "file.records", "version": 1, "checksum": S09_SOURCE_CHECKSUM}
    ]
    frozen = json.loads(BASE.FROZEN_CASES)
    assert len(frozen) == 60
    assert all(frozen[case]["sources"] == [] for case in S09_RUNTIME_BINDING_CASES)
    assert all(frozen[case]["approval"] is True for case in S09_RUNTIME_BINDING_CASES)
    assert "r.snapshot ? 'runtime_bindings'" in MIGRATION.PROFILE_GUARD
    assert "IS DISTINCT FROM" in MIGRATION.PROFILE_GUARD
    assert "pin->>'checksum' IS DISTINCT FROM wanted->>'checksum'" in MIGRATION.NEW_PIN_CHECK


@pytest.mark.parametrize("downgrade", [False, True])
def test_whole_function_compare_preserves_existing_objects_and_checks_history_first(
    monkeypatch: pytest.MonkeyPatch, downgrade: bool
) -> None:
    commands: list[str] = []
    monkeypatch.setattr(HELPER, "_execute", commands.append)
    if downgrade:
        MIGRATION.downgrade()
        assert commands.pop(0) == MIGRATION.DOWNGRADE_GUARD
    else:
        MIGRATION.upgrade()
    old, new = MIGRATION.original_body(), MIGRATION.updated_body()
    before, after = (new, old) if downgrade else (old, new)
    assert commands == [HELPER.replacement_sql(MIGRATION.FUNCTION, before, after)]
    assert "pg_get_functiondef(p.oid),p.prosrc" in commands[0]
    assert "original IS DISTINCT FROM $before$" in commands[0]
    assert "DROP FUNCTION" not in commands[0] and "DISABLE TRIGGER" not in commands[0]
    assert "SELECT 1 FROM public.evaluation_runs WHERE snapshot ? 'runtime_bindings'" in (
        MIGRATION.DOWNGRADE_GUARD
    )


@pytest.mark.parametrize("downgrade", [False, True])
def test_upgrade_and_guarded_downgrade_emit_only_the_expected_function_replacement(
    monkeypatch: pytest.MonkeyPatch, downgrade: bool
) -> None:
    monkeypatch.setenv(
        "GRIDCREW_DATABASE_URL", "postgresql+asyncpg://unused:unused@127.0.0.1:1/unused"
    )
    output = io.StringIO()
    config = Config(ROOT / "migrations/alembic.ini")
    config.output_buffer = output
    target = (
        MIGRATION.revision + ":" + MIGRATION.down_revision
        if downgrade
        else MIGRATION.down_revision + ":" + MIGRATION.revision
    )
    (command.downgrade if downgrade else command.upgrade)(config, target, sql=True)
    sql = output.getvalue()
    assert sql.count("DO $migration$") == 1
    assert "public.gridcrew_evaluation_run_graph()" in sql
    assert "CREATE TABLE" not in sql and "DROP TABLE" not in sql
    if downgrade:
        assert sql.index("runtime input binding history prevents downgrade") < sql.index(
            "DO $migration$"
        )
    else:
        assert MIGRATION.DOWNGRADE_GUARD not in sql
