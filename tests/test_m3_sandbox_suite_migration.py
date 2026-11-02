"""Historical sandbox scoring adoption retains exact guards and rejects an unfrozen source."""

from importlib import import_module

import pytest
from gridcrew_application.evaluation_rules import evaluation_rules

MIGRATION = import_module("migrations.versions.0085_m3_sandbox_task")
PREVIOUS = import_module("migrations.versions.0084_m3_compact_prompt_suite")


def test_historical_sandbox_scorer_adds_one_pin_without_changing_prior_guard_bytes() -> None:
    before, after = MIGRATION.original_body(), MIGRATION.updated_body()
    assert before == PREVIOUS.updated_body()
    assert MIGRATION.NEW_CODE == "3b0520791305b67a57f3506876b93743070750797ea85d464ae8761ff4042860"
    current = import_module("migrations.versions.0095_m3_integrity_prompt_suite")
    assert current.NEW_CODE == evaluation_rules(usage_based=True).scoring_code_checksum
    addition = ",\n                    '" + MIGRATION.NEW_CODE + "'"
    assert after.count(addition) == 1 and after.replace(addition, "", 1) == before
    assert MIGRATION.OLD_CODE in after and MIGRATION.NEW_CODE not in before


@pytest.mark.parametrize("downgrade", [False, True])
def test_unfrozen_source_refuses_all_migration_statements(
    monkeypatch: pytest.MonkeyPatch, downgrade: bool
) -> None:
    statements: list[str] = []
    monkeypatch.setattr(MIGRATION, "_execute", statements.append)
    monkeypatch.setattr(MIGRATION, "NEW_CODE", "0" * 64)
    with pytest.raises(ValueError, match="has not been frozen"):
        (MIGRATION.downgrade if downgrade else MIGRATION.upgrade)()
    assert statements == []


def test_suite_history_is_checked_before_any_destructive_downgrade_statement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    statements: list[str] = []
    monkeypatch.setattr(MIGRATION, "_execute", statements.append)
    MIGRATION.downgrade()
    assert statements[0] == MIGRATION.SUITE_DOWNGRADE_GUARD
    assert "public.suite_versions" in statements[0] and MIGRATION.NEW_CODE in statements[0]
    assert "USING ERRCODE='23514'" in statements[0]
    assert "sandbox Task history prevents destructive downgrade" in statements[1]
