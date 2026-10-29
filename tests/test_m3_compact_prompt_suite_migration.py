"""0084 admits only the frozen V16 scorer; offline checks never contact a database."""

import io
import re
from importlib import import_module
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from gridcrew_application.evaluation_rules import evaluation_rules

MIGRATION = import_module("migrations.versions.0084_m3_compact_prompt_suite")
PREVIOUS = import_module("migrations.versions.0083_m3_observation_window")
HELPER = import_module("migrations.versions.0062_m3_estimated_decision_graph")
ROOT = Path(__file__).resolve().parents[1]
FROZEN_CODE = "57ee64d9a5ad6065620cc4565b2136d650da04f74c62060410d25b268abace6f"


def test_compact_prompt_appends_only_current_source_and_retains_every_old_guard_byte() -> None:
    before, after = MIGRATION.original_body(), MIGRATION.updated_body()
    assert MIGRATION.revision == "0084_m3_compact_prompt_suite"
    assert len(MIGRATION.revision) <= 32
    assert MIGRATION.down_revision == PREVIOUS.revision
    assert MIGRATION.FUNCTION == "gridcrew_suite_version_guard"
    assert before == PREVIOUS.updated_body()
    assert MIGRATION.OLD_CODE == PREVIOUS.NEW_CODE
    assert MIGRATION.NEW_CODE == FROZEN_CODE != "0" * 64
    assert MIGRATION.NEW_CODE == evaluation_rules(usage_based=True).scoring_code_checksum
    addition = ",\n                    '" + MIGRATION.NEW_CODE + "'"
    assert MIGRATION.NEW_CODE not in before
    assert after.count(addition) == 1 and after.replace(addition, "", 1) == before
    old_codes = set(re.findall(r"'[0-9a-f]{64}'", before))
    assert {"'" + PREVIOUS.NEW_CODE + "'", "'" + PREVIOUS.OLD_CODE + "'"} <= old_codes
    assert set(re.findall(r"'[0-9a-f]{64}'", after)) - old_codes == {"'" + FROZEN_CODE + "'"}
    assert MIGRATION.__file__ is not None
    assert "gridcrew_application" not in Path(MIGRATION.__file__).read_text()
    assert ScriptDirectory.from_config(Config(ROOT / "migrations/alembic.ini")).get_heads() == [
        MIGRATION.revision
    ]


@pytest.mark.parametrize("downgrade", [False, True])
def test_guarded_replacement_preserves_function_attributes_and_never_writes_business_rows(
    monkeypatch: pytest.MonkeyPatch, downgrade: bool
) -> None:
    statements: list[str] = []
    monkeypatch.setattr(HELPER, "_execute", statements.append)
    (MIGRATION.downgrade if downgrade else MIGRATION.upgrade)()
    if downgrade:
        assert statements.pop(0) == MIGRATION.DOWNGRADE_GUARD
    old, new = MIGRATION.original_body(), MIGRATION.updated_body()
    assert statements == [
        HELPER.replacement_sql(MIGRATION.FUNCTION, new, old)
        if downgrade
        else HELPER.replacement_sql(MIGRATION.FUNCTION, old, new)
    ]
    assert "original IS DISTINCT FROM $before$" in statements[0]
    assert "SELECT pg_get_functiondef(p.oid),p.prosrc" in statements[0]
    assert all(
        part not in statements[0].upper()
        for part in ("DROP FUNCTION", "ALTER TABLE", "DISABLE TRIGGER", "GRANT ", "REVOKE ")
    )


@pytest.mark.parametrize("downgrade", [False, True])
def test_unfrozen_source_cannot_execute_any_migration_statement(
    monkeypatch: pytest.MonkeyPatch, downgrade: bool
) -> None:
    statements: list[str] = []
    monkeypatch.setattr(HELPER, "_execute", statements.append)
    monkeypatch.setattr(MIGRATION, "NEW_CODE", "0" * 64)
    with pytest.raises(ValueError, match="not been frozen"):
        (MIGRATION.downgrade if downgrade else MIGRATION.upgrade)()
    assert statements == []


def test_new_source_history_blocks_downgrade_without_deleting_or_relabeling_facts() -> None:
    guard = MIGRATION.DOWNGRADE_GUARD
    assert "public.suite_versions" in guard and guard.count(FROZEN_CODE) == 1
    assert "USING ERRCODE='23514'" in guard
    assert all(part not in guard.upper() for part in ("DELETE ", "UPDATE ", "STATUS", "TENANT_ID"))


@pytest.mark.parametrize("downgrade", [False, True])
def test_offline_alembic_emits_only_the_guarded_whole_body_replacement(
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
    assert "public.gridcrew_suite_version_guard()" in sql
    assert all(part not in sql for part in ("CREATE TABLE", "DROP TABLE", "DELETE FROM"))
    if downgrade:
        assert sql.index("compact prompt suite history prevents downgrade") < sql.index(
            "DO $migration$"
        )
