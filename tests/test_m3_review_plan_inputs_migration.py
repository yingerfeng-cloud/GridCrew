"""Exact additive adoption of the composed-file observer; retain historical SQL and data."""

from importlib import import_module
from types import ModuleType

import pytest

HISTORICAL = import_module("migrations.versions.0115_m3_review_plan_inputs")
CURRENT = import_module("migrations.versions.0116_m3_repair_feedback")
HELPER = import_module("migrations.versions.0062_m3_estimated_decision_graph")


@pytest.fixture(params=[HISTORICAL, CURRENT], ids=lambda migration: migration.revision)
def migration(request: pytest.FixtureRequest) -> ModuleType:
    module = request.param
    assert isinstance(module, ModuleType)
    return module


def test_exact_scoring_pins_and_migration_lineage() -> None:
    assert HISTORICAL.down_revision == "0114_m3_review_prompt30"
    assert HISTORICAL.NEW_CODE == "1c05c920e3a458918d79cea120822b72ee31c621dba44cc78033ce0a61a746ac"
    assert CURRENT.down_revision == HISTORICAL.revision
    assert CURRENT.NEW_CODE == "4e04f066189b6c454b8febe6b9fe37c2c5a024b32c6d2f68a4dd9b9c32dcd08c"


def test_only_two_new_source_allowances_change_the_complete_prior_guard(
    migration: ModuleType,
) -> None:
    assert len(migration.revision) <= 32
    before, after = migration.original_body(), migration.updated_body()
    assert before == migration.PREVIOUS.updated_body()
    assert after.count(migration.NEW_CODE) == 2
    assert (
        after.replace(migration.NEW_CHECK, migration.OLD_CHECK, 1).replace(
            migration.NEW_PRIOR_CHECK, migration.OLD_PRIOR_CHECK, 1
        )
        == before
    )
    assert migration.unchanged_guards_sql() == migration.PREVIOUS.unchanged_guards_sql()


@pytest.mark.parametrize("down", [False, True])
def test_one_guarded_function_replacement_and_no_business_data_mutation(
    migration: ModuleType, monkeypatch: pytest.MonkeyPatch, down: bool
) -> None:
    statements: list[str] = []
    monkeypatch.setattr(HELPER, "_execute", statements.append)
    (migration.downgrade if down else migration.upgrade)()
    assert statements == ([migration.DOWNGRADE_GUARD] if down else []) + [
        migration.unchanged_guards_sql(),
        HELPER.replacement_sql(
            migration.FUNCTION,
            migration.updated_body() if down else migration.original_body(),
            migration.original_body() if down else migration.updated_body(),
        ),
    ]
    assert all(
        token not in "\n".join(statements).upper()
        for token in ("DELETE ", "UPDATE PUBLIC.", "ALTER TABLE", "GRANT ", "REVOKE ")
    )


@pytest.mark.parametrize("pin", ["0" * 64, "F" * 64, "short", HISTORICAL.OLD_CODE])
def test_invalid_or_reused_code_fails_before_any_sql(
    migration: ModuleType, monkeypatch: pytest.MonkeyPatch, pin: str
) -> None:
    statements: list[str] = []
    monkeypatch.setattr(HELPER, "_execute", statements.append)
    monkeypatch.setattr(migration, "NEW_CODE", pin)
    with pytest.raises(ValueError):
        migration.upgrade()
    assert not statements


def test_downgrade_cannot_drop_adopted_history(migration: ModuleType) -> None:
    assert migration.NEW_CODE in migration.DOWNGRADE_GUARD
    assert "public.suite_versions" in migration.DOWNGRADE_GUARD
    assert "USING ERRCODE='23514'" in migration.DOWNGRADE_GUARD
