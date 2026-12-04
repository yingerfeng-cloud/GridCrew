"""Offline DDL contract checks only; native PostgreSQL execution remains required."""

from tests.test_m3_calibration_schema import migration_literal


def test_same_ledger_calculation_migration_keeps_original_calibration_and_unknown_guards() -> None:
    previous = migration_literal("0053_m3_calibration_budget.py", "UPGRADE")
    upgrade = migration_literal("0054_m3_test_cost_basis.py", "UPGRADE")
    downgrade = migration_literal("0054_m3_test_cost_basis.py", "DOWNGRADE")
    start, end = previous.index("BEGIN"), previous.index("a.settled_amount <>")
    assert previous[start:end] in upgrade
    assert downgrade.rstrip().endswith(previous.rstrip())
    for predicate in (
        "uq_model_budget_test_calculation",
        "p.kind = 'primary'",
        "s.kind = 'additional'",
        "s.kind = 'test_calculation'",
        "o.external_receipt->>'profile' = 'gridcrew.model.preparation.v2'",
        "r.state IN ('held','pending') AND EXISTS",
        "r.state = 'pending' AND r.sent_at IS NULL",
        "test calculation history prevents downgrade",
    ):
        assert predicate in (upgrade + downgrade)
