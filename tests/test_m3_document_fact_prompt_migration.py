"""0082 appends the document-fact Prompt source without changing prior Suite guards."""

import io
import re
from importlib import import_module
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from gridcrew_application.evaluation_rules import evaluation_rules

MIGRATION = import_module("migrations.versions.0082_m3_document_fact_prompt")
PREVIOUS = import_module("migrations.versions.0081_m3_reference_access_view")
HELPER = import_module("migrations.versions.0062_m3_estimated_decision_graph")
ROOT = Path(__file__).resolve().parents[1]
FROZEN_CODE = "a0b47b7edb6e5f54be8a4b6e6fcc4c9250a308365ea06680d213688ab470779f"


def test_document_fact_prompt_appends_only_its_frozen_source_and_retains_all_old_bytes() -> None:
    before, after = MIGRATION.original_body(), MIGRATION.updated_body()
    assert MIGRATION.revision == "0082_m3_document_fact_prompt"
    assert MIGRATION.down_revision == PREVIOUS.revision
    assert MIGRATION.FUNCTION == "gridcrew_suite_version_guard"
    assert before == PREVIOUS.updated_body()
    assert MIGRATION.OLD_CODE == PREVIOUS.NEW_CODE
    assert MIGRATION.NEW_CODE == FROZEN_CODE
    assert MIGRATION.NEW_CODE == evaluation_rules(usage_based=True).scoring_code_checksum
    addition = ",\n                    '" + MIGRATION.NEW_CODE + "'"
    assert MIGRATION.NEW_CODE not in before
    assert after.count(addition) == 1 and after.replace(addition, "", 1) == before
    assert after.replace(MIGRATION.NEW_CHECK, MIGRATION.OLD_CHECK, 1) == before
    old_codes = set(re.findall(r"'[0-9a-f]{64}'", before))
    assert {"'" + PREVIOUS.NEW_CODE + "'", "'" + PREVIOUS.OLD_CODE + "'"} <= old_codes
    assert old_codes < set(re.findall(r"'[0-9a-f]{64}'", after))
    assert set(re.findall(r"'[0-9a-f]{64}'", after)) - old_codes == {"'" + FROZEN_CODE + "'"}
    assert MIGRATION.__file__ is not None
    assert "gridcrew_application" not in Path(MIGRATION.__file__).read_text()


@pytest.mark.parametrize("downgrade", [False, True])
def test_guarded_replacement_preserves_objects_and_never_rewrites_business_rows(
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
        assert sql.index("document fact prompt suite history prevents downgrade") < sql.index(
            "DO $migration$"
        )
