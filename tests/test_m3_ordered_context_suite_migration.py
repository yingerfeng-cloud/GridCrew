"""0092 offline source/SQL checks; no database execution or acceptance score."""

import io
from importlib import import_module
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from gridcrew_application.evaluation_rules import evaluation_rules

from scripts.m3_database_support import migration_head

MIGRATION = import_module("migrations.versions.0092_m3_ordered_context_suite")
PREVIOUS = import_module("migrations.versions.0091_m3_prior_fault_inputs")
HELPER = import_module("migrations.versions.0062_m3_estimated_decision_graph")
ROOT = Path(__file__).resolve().parents[1]


def test_exact_historical0092_and_two_only_scorer_additions_preserve_0091_body() -> None:
    assert migration_head(ROOT) == "0107_m3_native_argument_suite"
    assert MIGRATION.revision == "0092_m3_ordered_context_suite"
    assert len(MIGRATION.revision) <= 32 and MIGRATION.down_revision == PREVIOUS.revision
    assert MIGRATION.OLD_CODE == PREVIOUS.NEW_CODE
    current = import_module("migrations.versions.0107_m3_native_argument_suite")
    assert current.NEW_CODE == evaluation_rules(usage_based=True).scoring_code_checksum
    assert import_module("migrations.versions.0093_m3_role_boundaries_v4").SUITE.NEW_CODE == (
        MIGRATION.NEW_CODE
    )
    before, after = MIGRATION.original_body(), MIGRATION.updated_body()
    assert before == PREVIOUS.updated_body(MIGRATION.FUNCTION)
    assert after.count(MIGRATION.NEW_CODE) == 2
    assert after.count(MIGRATION.OLD_CODE) == before.count(MIGRATION.OLD_CODE) == 2
    assert (
        after.replace(MIGRATION.NEW_PRIOR_CHECK, MIGRATION.OLD_PRIOR_CHECK, 1).replace(
            MIGRATION.NEW_CHECK, MIGRATION.OLD_CHECK, 1
        )
        == before
    )
    assert "IS DISTINCT FROM" in MIGRATION.NEW_PRIOR_CHECK
    assert " AND " in MIGRATION.NEW_PRIOR_CHECK
    assert "gridcrew.m3.synthetic.requests.v3" in after


def test_unchanged_dataset_and_case_input_sources_are_asserted_without_replacement() -> None:
    sql = MIGRATION.unchanged_guards_sql()
    assert sql.count("SELECT p.prosrc INTO original") == 2
    for name in PREVIOUS.FUNCTIONS:
        if name == MIGRATION.FUNCTION:
            continue
        assert f"public.{name}()" in sql and PREVIOUS.updated_body(name) in sql
    assert "EXECUTE" not in sql and "IS DISTINCT FROM" in sql
    assert "prior_fault_case_inputs" in sql and "b.record_checksum=r.record_checksum" in sql


@pytest.mark.parametrize("down", [False, True])
def test_one_guarded_replace_and_history_fence_preserve_original_function_metadata(
    monkeypatch: pytest.MonkeyPatch, down: bool
) -> None:
    statements: list[str] = []
    monkeypatch.setattr(HELPER, "_execute", statements.append)
    (MIGRATION.downgrade if down else MIGRATION.upgrade)()
    if down:
        assert statements.pop(0) == MIGRATION.DOWNGRADE_GUARD
    assert statements.pop(0) == MIGRATION.unchanged_guards_sql()
    assert statements == [
        HELPER.replacement_sql(
            MIGRATION.FUNCTION,
            MIGRATION.updated_body() if down else MIGRATION.original_body(),
            MIGRATION.original_body() if down else MIGRATION.updated_body(),
        )
    ]
    assert "pg_get_functiondef(p.oid),p.prosrc" in statements[0]
    assert "original IS DISTINCT FROM $before$" in statements[0]
    assert all(
        part not in statements[0].upper()
        for part in ("DROP FUNCTION", "DISABLE TRIGGER", "ALTER TABLE", "GRANT ", "REVOKE ")
    )


@pytest.mark.parametrize("down", [False, True])
@pytest.mark.parametrize("pin", ["0" * 64, "F" * 64, "short", PREVIOUS.NEW_CODE])
def test_unfrozen_or_historical_pin_never_executes_statements(
    monkeypatch: pytest.MonkeyPatch, down: bool, pin: str
) -> None:
    statements: list[str] = []
    monkeypatch.setattr(HELPER, "_execute", statements.append)
    monkeypatch.setattr(MIGRATION, "NEW_CODE", pin)
    with pytest.raises(ValueError, match="not been frozen"):
        (MIGRATION.downgrade if down else MIGRATION.upgrade)()
    assert statements == []


def test_new_suite_history_downgrade_guard_keeps_old_ae09_rows_readable() -> None:
    guard = MIGRATION.DOWNGRADE_GUARD
    assert guard.count(MIGRATION.NEW_CODE) == 1 and MIGRATION.OLD_CODE not in guard
    assert "public.suite_versions" in guard and "USING ERRCODE='23514'" in guard
    assert all(token not in guard.upper() for token in ("DELETE ", "UPDATE ", "ALTER TABLE"))


@pytest.mark.parametrize("down", [False, True])
def test_offline_upgrade_downgrade_emit_exact_0092_chain_and_no_schema_expansion(
    monkeypatch: pytest.MonkeyPatch, down: bool
) -> None:
    monkeypatch.setenv(
        "GRIDCREW_DATABASE_URL", "postgresql+asyncpg://unused:unused@127.0.0.1:1/unused"
    )
    output = io.StringIO()
    config = Config(ROOT / "migrations/alembic.ini")
    config.output_buffer = output
    target = (
        f"{MIGRATION.revision}:{MIGRATION.down_revision}"
        if down
        else f"{MIGRATION.down_revision}:{MIGRATION.revision}"
    )
    (command.downgrade if down else command.upgrade)(config, target, sql=True)
    sql = output.getvalue()
    assert sql.count("DO $migration$") == 1 and sql.count("DO $ordered_guards$") == 1
    assert "public.gridcrew_suite_version_guard()" in sql
    assert all(token not in sql for token in ("CREATE TABLE", "DROP TABLE", "DELETE FROM"))
    if down:
        assert sql.index("ordered context Suite history prevents downgrade") < sql.index(
            "DO $ordered_guards$"
        )
