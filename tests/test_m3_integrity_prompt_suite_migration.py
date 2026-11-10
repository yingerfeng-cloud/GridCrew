"""Exact additive adoption of the input observer; retain historical SQL and data."""

from importlib import import_module

import pytest
from gridcrew_application.evaluation_rules import evaluation_rules

from scripts.m3_database_support import migration_head

M = import_module("migrations.versions.0095_m3_integrity_prompt_suite")
HELPER = import_module("migrations.versions.0062_m3_estimated_decision_graph")


def test_only_two_new_source_allowances_change_the_complete_prior_guard() -> None:
    assert migration_head() == "0106_m3_calibration_test_costs"
    assert M.down_revision == M.PREVIOUS.revision and len(M.revision) <= 32
    assert M.NEW_CODE == "57bc6056b871ebdb9e8a9dacda0458990433c88d5c209b253a99aac57e71f9ab"
    assert M.NEW_CODE != evaluation_rules(usage_based=True).scoring_code_checksum
    before, after = M.original_body(), M.updated_body()
    assert before == M.PREVIOUS.updated_body()
    assert after.count(M.NEW_CODE) == 2
    assert (
        after.replace(M.NEW_CHECK, M.OLD_CHECK, 1).replace(M.NEW_PRIOR_CHECK, M.OLD_PRIOR_CHECK, 1)
        == before
    )
    assert M.unchanged_guards_sql() == M.PREVIOUS.unchanged_guards_sql()


@pytest.mark.parametrize("down", [False, True])
def test_one_guarded_function_replacement_and_no_business_data_mutation(
    monkeypatch: pytest.MonkeyPatch, down: bool
) -> None:
    statements: list[str] = []
    monkeypatch.setattr(HELPER, "_execute", statements.append)
    (M.downgrade if down else M.upgrade)()
    assert statements == ([M.DOWNGRADE_GUARD] if down else []) + [
        M.unchanged_guards_sql(),
        HELPER.replacement_sql(
            M.FUNCTION,
            M.updated_body() if down else M.original_body(),
            M.original_body() if down else M.updated_body(),
        ),
    ]
    assert all(
        token not in "\n".join(statements).upper()
        for token in ("DELETE ", "UPDATE PUBLIC.", "ALTER TABLE", "GRANT ", "REVOKE ")
    )


@pytest.mark.parametrize("pin", ["0" * 64, "F" * 64, "short", M.OLD_CODE])
def test_invalid_or_reused_code_fails_before_any_sql(
    monkeypatch: pytest.MonkeyPatch, pin: str
) -> None:
    statements: list[str] = []
    monkeypatch.setattr(HELPER, "_execute", statements.append)
    monkeypatch.setattr(M, "NEW_CODE", pin)
    with pytest.raises(ValueError):
        M.upgrade()
    assert not statements


def test_downgrade_cannot_drop_adopted_history() -> None:
    assert M.NEW_CODE in M.DOWNGRADE_GUARD
    assert "public.suite_versions" in M.DOWNGRADE_GUARD
    assert "USING ERRCODE='23514'" in M.DOWNGRADE_GUARD
