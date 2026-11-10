"""Global commit validation stays intact while PostgreSQL can plan complete scans."""

from importlib import import_module

from scripts.m3_database_support import migration_head

M = import_module("migrations.versions.0100_m3_commit_query_plans")


def test_complete_input_condition_and_historical_repair_checks_are_unchanged() -> None:
    before, after = M.original_body(), M.updated_body()
    assert M.down_revision == "0099_m3_exact_args_suite"
    assert migration_head() == "0106_m3_calibration_test_costs"
    assert after.replace(M.NEW_OPEN, M.OLD_OPEN, 1).replace(M.NEW_CLOSE, M.OLD_CLOSE, 1) == before
    assert after.count("SELECT count(*) FROM model_call_send_bindings b") == 1
    assert after.count("model send differs from captured input") == 1
