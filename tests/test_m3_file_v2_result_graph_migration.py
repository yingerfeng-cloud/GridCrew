"""Offline guarded File V2 graph additions; actual PostgreSQL is a separate gate."""

import io
from importlib import import_module
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config

MIGRATION = import_module("migrations.versions.0075_m3_file_v2_result_graph")
HELPER = import_module("migrations.versions.0062_m3_estimated_decision_graph")
ROOT = Path(__file__).resolve().parents[1]


def test_v2_additions_preserve_every_other_original_graph_condition() -> None:
    old, new = MIGRATION.original_bodies(), MIGRATION.updated_bodies()
    assert MIGRATION.down_revision == "0074_m3_typed_structure_suite"
    assert set(old) == {MIGRATION.DISPATCH, MIGRATION.RESULT, MIGRATION.DELIVERY}
    for name, replacements in (
        (MIGRATION.DISPATCH, ((MIGRATION.OLD_DISPATCH, MIGRATION.NEW_DISPATCH),)),
        (
            MIGRATION.RESULT,
            (
                (MIGRATION.OLD_RESULT, MIGRATION.NEW_RESULT),
                (MIGRATION.OLD_RESULT_BINDING, MIGRATION.NEW_RESULT_BINDING),
            ),
        ),
        (MIGRATION.DELIVERY, ((MIGRATION.OLD_DELIVERY, MIGRATION.NEW_DELIVERY),)),
    ):
        restored = new[name]
        for before, after in replacements:
            assert old[name].count(before) == new[name].count(after) == 1
            restored = restored.replace(after, before)
        assert restored == old[name]
    assert "(body->'schema_version')::text='2'" in new[MIGRATION.DISPATCH]
    assert MIGRATION.FILE_BINDING_V1 in new[MIGRATION.DISPATCH]
    assert MIGRATION.FILE_BINDING_V2 in new[MIGRATION.DISPATCH]
    assert "COALESCE" in MIGRATION.NEW_DELIVERY
    assert all(
        "gridcrew.task.agent.delivery.v" + str(v) in MIGRATION.NEW_DELIVERY for v in (1, 2, 3)
    )


@pytest.mark.parametrize("downgrade", [False, True])
def test_guarded_replacement_and_history_fence_precede_mutation(
    monkeypatch: pytest.MonkeyPatch, downgrade: bool
) -> None:
    statements: list[str] = []
    monkeypatch.setattr(HELPER, "_execute", statements.append)
    (MIGRATION.downgrade if downgrade else MIGRATION.upgrade)()
    if downgrade:
        assert statements.pop(0) == MIGRATION.DOWNGRADE_GUARD
    old, new = MIGRATION.original_bodies(), MIGRATION.updated_bodies()
    assert statements == [
        HELPER.replacement_sql(name, new[name], old[name])
        if downgrade
        else HELPER.replacement_sql(name, old[name], new[name])
        for name in old
    ]
    assert all("original IS DISTINCT FROM $before$" in stmt for stmt in statements)
    assert "public.file_tool_dispatches" in MIGRATION.DOWNGRADE_GUARD
    assert "public.activity_operations" in MIGRATION.DOWNGRADE_GUARD
    assert "'gridcrew.task.agent.delivery.v3'" in MIGRATION.DOWNGRADE_GUARD


@pytest.mark.parametrize("downgrade", [False, True])
def test_real_alembic_offline_replaces_three_functions_without_row_writes(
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
    assert all(
        term not in sql.upper()
        for term in (
            "DROP TABLE",
            "CREATE TABLE",
            "DELETE FROM",
            "UPDATE PUBLIC.",
            "DISABLE TRIGGER",
        )
    )
    if downgrade:
        assert sql.index("history prevents downgrade") < sql.index("DO $migration$")
