"""0077 is a frozen, history-preserving three-function replacement without data rewrites."""

import io
import json
from importlib import import_module
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from gridcrew_application.evaluation_request_inputs import synthetic_request_manifest
from gridcrew_application.evaluation_rules import evaluation_rules

MIGRATION = import_module("migrations.versions.0077_m3_explicit_case_requests")
PREVIOUS = import_module("migrations.versions.0076_m3_prompt_parameter_suite")
HELPER = import_module("migrations.versions.0062_m3_estimated_decision_graph")
ROOT = Path(__file__).resolve().parents[1]


def test_frozen_manifest_and_source_pin_preserve_the_original_case_corpus() -> None:
    assert MIGRATION.down_revision == PREVIOUS.revision
    assert json.loads(MIGRATION.MANIFEST_JSON) == synthetic_request_manifest().model_dump(
        mode="json"
    )
    assert len(MIGRATION.FROZEN_V2_INPUTS) == 60
    assert MIGRATION.NEW_CODE == evaluation_rules(usage_based=True).scoring_code_checksum
    name = "gridcrew_suite_version_guard"
    before, after = MIGRATION.original_body(name), MIGRATION.updated_body(name)
    assert before == PREVIOUS.updated_body()
    addition = ",\n                    '" + MIGRATION.NEW_CODE + "'"
    assert after.count(addition) == 1 and after.replace(addition, "", 1) == before
    assert MIGRATION.OLD_CODE in before and MIGRATION.OLD_CODE in after
    assert MIGRATION.__file__ is not None
    assert "gridcrew_application" not in Path(MIGRATION.__file__).read_text()


@pytest.mark.parametrize("downgrade", [False, True])
def test_all_replacements_preserve_whole_installed_bodies_and_never_rebuild_objects(
    monkeypatch: pytest.MonkeyPatch, downgrade: bool
) -> None:
    statements: list[str] = []
    monkeypatch.setattr(HELPER, "_execute", statements.append)
    (MIGRATION.downgrade if downgrade else MIGRATION.upgrade)()
    if downgrade:
        assert statements.pop(0) == MIGRATION.DOWNGRADE_GUARD
    names = list(reversed(MIGRATION.FUNCTIONS)) if downgrade else list(MIGRATION.FUNCTIONS)
    expected = []
    for name in names:
        old, new = MIGRATION.original_body(name), MIGRATION.updated_body(name)
        before, after = (new, old) if downgrade else (old, new)
        expected.append(HELPER.replacement_sql(name, before, after))
    assert statements == expected and len(statements) == 3
    assert all("original IS DISTINCT FROM $before$" in sql for sql in statements)
    assert all("pg_get_functiondef(p.oid),p.prosrc" in sql for sql in statements)
    assert all(
        token not in sql.upper()
        for sql in statements
        for token in ("DROP FUNCTION", "DISABLE TRIGGER", "ALTER TABLE", "GRANT ", "REVOKE ")
    )


def test_unfinished_source_or_input_freeze_fails_before_any_ddl(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    statements: list[str] = []
    monkeypatch.setattr(HELPER, "_execute", statements.append)
    with monkeypatch.context() as scoped:
        scoped.setattr(MIGRATION, "NEW_CODE", "0" * 64)
        with pytest.raises(ValueError, match="observer source"):
            MIGRATION.upgrade()
    with monkeypatch.context() as scoped:
        scoped.setattr(MIGRATION, "FROZEN_V2_INPUTS", {})
        with pytest.raises(ValueError, match="formatter"):
            MIGRATION.upgrade()
    assert not statements


def test_both_new_dataset_and_suite_history_block_downgrade_before_mutation() -> None:
    guard = MIGRATION.DOWNGRADE_GUARD
    assert "public.dataset_versions" in guard and "schema_version'='2'" in guard
    assert "public.suite_versions" in guard and guard.count(MIGRATION.NEW_CODE) == 1
    assert "USING ERRCODE='23514'" in guard
    assert all(
        token not in guard.upper() for token in ("DELETE ", "UPDATE ", "STATUS", "TENANT_ID")
    )


@pytest.mark.parametrize("downgrade", [False, True])
def test_real_alembic_offline_emits_only_the_three_guarded_function_replacements(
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
    assert sql.count("DO $migration$") == 3
    assert all("public." + name + "()" in sql for name in MIGRATION.FUNCTIONS)
    assert all(token not in sql for token in ("CREATE TABLE", "DROP TABLE", "DELETE FROM"))
    if downgrade:
        assert sql.index("explicit case request history prevents downgrade") < sql.index(
            "DO $migration$"
        )
