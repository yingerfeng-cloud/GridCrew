"""0094 offline source and SQL checks; no database, provider or acceptance score."""

import hashlib
import io
import re
from importlib import import_module, resources
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from gridcrew_application.evaluation_observers import pinned_evaluation_rules
from gridcrew_application.evaluation_privacy_witness import privacy_witness_verifier_checksum
from gridcrew_application.evaluation_rules import evaluation_rules
from gridcrew_contracts.evaluation_suites import FrozenEvaluationRules
from pydantic import ValidationError

from scripts.m3_database_support import migration_head

MIGRATION = import_module("migrations.versions.0094_m3_privacy_witness_suite")
PREVIOUS = import_module("migrations.versions.0093_m3_role_boundaries_v4")
HELPER = import_module("migrations.versions.0062_m3_estimated_decision_graph")
ROOT = Path(__file__).resolve().parents[1]


def test_exact_current_source_has_only_two_additive_sql_allowances() -> None:
    assert migration_head(ROOT) == "0095_m3_integrity_prompt_suite"
    assert MIGRATION.revision == "0094_m3_privacy_witness_suite"
    assert len(MIGRATION.revision) <= 32 and MIGRATION.down_revision == PREVIOUS.revision
    assert MIGRATION.OLD_CODE == PREVIOUS.NEW_CODE
    package, digest = resources.files("gridcrew_application"), hashlib.sha256()
    for name in (
        "evaluation.py",
        "evaluation_preparation.py",
        "evaluation_rules.py",
        "evaluation_usage_judgments.py",
        "evaluation_input_rechecks.py",
    ):
        digest.update(name.encode() + b"\0" + package.joinpath(name).read_bytes())
    assert digest.hexdigest() == evaluation_rules(usage_based=True).scoring_code_checksum
    assert MIGRATION.NEW_CODE == "8461885313e12c5dc7b058b3ec3727f2e840f3861175af61c9898ad0344507f5"
    before, after = MIGRATION.original_body(), MIGRATION.updated_body()
    assert before == PREVIOUS.updated_suite_body()
    assert after.count(MIGRATION.NEW_CODE) == 2
    assert before.count(MIGRATION.OLD_CODE) == after.count(MIGRATION.OLD_CODE) == 2
    assert (
        after.replace(MIGRATION.NEW_CHECK, MIGRATION.OLD_CHECK, 1).replace(
            MIGRATION.NEW_PRIOR_CHECK, MIGRATION.OLD_PRIOR_CHECK, 1
        )
        == before
    )
    assert re.findall(r"'[0-9a-f]{64}'", MIGRATION.NEW_CHECK) == [
        *re.findall(r"'[0-9a-f]{64}'", MIGRATION.OLD_CHECK),
        "'" + MIGRATION.NEW_CODE + "'",
    ]
    assert " AND " in MIGRATION.NEW_PRIOR_CHECK
    assert "gridcrew.m3.synthetic.requests.v3" in after


def test_dynamic_witness_pin_needs_no_historical_sql_shape_relaxation() -> None:
    original = MIGRATION.original_body()
    assert "jsonb_object_keys" not in original
    assert "privacy_witness_verifier_checksum" not in original
    assert "observer_code" not in original
    pin = pinned_evaluation_rules(usage_based=True)
    assert (
        pin.scoring_code_checksum
        == import_module("migrations.versions.0095_m3_integrity_prompt_suite").NEW_CODE
    )
    assert pin.observer_code is not None
    assert pin.privacy_witness_verifier_checksum == privacy_witness_verifier_checksum()
    body = pin.model_dump(mode="json")
    assert FrozenEvaluationRules.model_validate(body) == pin
    for profile in ("passed", "gridcrew.m3.evaluation.rules.v3"):
        with pytest.raises(ValidationError):
            FrozenEvaluationRules.model_validate({**body, "profile": profile})
    with pytest.raises(ValidationError):
        FrozenEvaluationRules.model_validate({**body, "passed": True})


def test_unchanged_parent_guards_are_asserted_without_replacement() -> None:
    sql = MIGRATION.unchanged_guards_sql()
    assert sql == PREVIOUS.SUITE.unchanged_guards_sql()
    assert sql.count("SELECT p.prosrc INTO original") == 2
    assert "EXECUTE" not in sql
    assert "IS DISTINCT FROM" in sql
    assert "gridcrew_dataset_version_guard" in sql
    assert "gridcrew_evaluation_case_input_guard" in sql
    assert "gridcrew_validate_position_blueprint" not in sql


@pytest.mark.parametrize("down", [False, True])
def test_single_whole_source_replace_preserves_function_identity(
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
        token not in statements[0].upper()
        for token in (
            "DROP FUNCTION",
            "DISABLE TRIGGER",
            "ALTER TABLE",
            "GRANT ",
            "REVOKE ",
            "UPDATE PUBLIC.",
            "DELETE FROM",
        )
    )


@pytest.mark.parametrize("down", [False, True])
@pytest.mark.parametrize(
    "pin", ["0" * 64, "F" * 64, "short", PREVIOUS.NEW_CODE, PREVIOUS.SUITE.NEW_CODE]
)
def test_unfrozen_or_historical_pin_cannot_execute_any_sql(
    monkeypatch: pytest.MonkeyPatch, down: bool, pin: str
) -> None:
    statements: list[str] = []
    monkeypatch.setattr(HELPER, "_execute", statements.append)
    monkeypatch.setattr(MIGRATION, "NEW_CODE", pin)
    with pytest.raises(ValueError, match="not been frozen"):
        (MIGRATION.downgrade if down else MIGRATION.upgrade)()
    assert statements == []


@pytest.mark.parametrize("marker", [MIGRATION.OLD_CHECK, MIGRATION.OLD_PRIOR_CHECK])
def test_damaged_historical_source_fails_closed(
    monkeypatch: pytest.MonkeyPatch, marker: str
) -> None:
    source = PREVIOUS.updated_suite_body()
    monkeypatch.setattr(PREVIOUS, "updated_suite_body", lambda: source.replace(marker, "", 1))
    with pytest.raises(ValueError, match="Unexpected complete 0093"):
        MIGRATION.updated_body()


def test_downgrade_fences_all_new_source_history_without_mutating_rows() -> None:
    guard = MIGRATION.DOWNGRADE_GUARD
    assert guard.count(MIGRATION.NEW_CODE) == 1
    assert MIGRATION.OLD_CODE not in guard
    assert "public.suite_versions" in guard and "USING ERRCODE='23514'" in guard
    assert all(
        token not in guard.upper()
        for token in ("DELETE ", "UPDATE ", "ALTER TABLE", "STATUS", "TENANT_ID")
    )


@pytest.mark.parametrize("down", [False, True])
def test_exact_offline_upgrade_and_downgrade_emit_one_function_replace(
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
    assert sql.count("DO $migration$") == sql.count("DO $ordered_guards$") == 1
    assert "public.gridcrew_suite_version_guard()" in sql
    assert all(token not in sql for token in ("CREATE TABLE", "DROP TABLE", "DELETE FROM"))
    assert "UPDATE suite_versions" not in sql
    if down:
        assert sql.index("privacy witness Suite history prevents downgrade") < sql.index(
            "DO $ordered_guards$"
        )
