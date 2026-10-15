"""Offline admission DDL/model consistency only; not native database proof."""

import ast
import re
from pathlib import Path
from typing import cast

import pytest
from gridcrew_persistence.capability_attempt_models import SkillAttempt, ToolCallAttempt
from sqlalchemy import Table
from sqlalchemy.dialects.postgresql.base import PGDialect
from sqlalchemy.schema import CreateTable


def ddl() -> str:
    tree = ast.parse(Path("migrations/versions/0038_m3_capability_attempts.py").read_text())
    value = next(
        ast.literal_eval(n.value)
        for n in tree.body
        if isinstance(n, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "DDL" for t in n.targets)
    )
    assert isinstance(value, str)
    return value


@pytest.mark.parametrize(
    "model,parent", [(SkillAttempt, "skill_runs"), (ToolCallAttempt, "tool_calls")]
)
def test_each_attempt_has_scoped_registration_native_run_and_actor_refs(
    model: type[SkillAttempt] | type[ToolCallAttempt], parent: str
) -> None:
    table = cast(Table, model.__table__)
    fks = {fk.name: fk for fk in table.foreign_key_constraints}
    assert len(fks) == (3 if model is SkillAttempt else 4)
    assert all(next(iter(fk.column_keys)) == "tenant_id" for fk in fks.values())
    assert {
        e.target_fullname.split(".")[0] for e in fks[f"fk_{table.name}_registration"].elements
    } == {parent}
    compiled = str(CreateTable(table).compile(dialect=PGDialect()))  # type: ignore[no-untyped-call]
    if model is ToolCallAttempt:
        additions = ("parent_skill_attempt_id ", "CONSTRAINT fk_tool_attempts_parent_skill ")
        compiled = "\n".join(
            line for line in compiled.splitlines() if not line.lstrip().startswith(additions)
        )
        compiled = re.sub(r",\s*\n\)", "\n)", compiled)
    match = re.search(r"CREATE TABLE " + table.name + r"\s*\(.*?\n\)", ddl(), re.S)
    assert (
        match is not None
        and re.sub(r"\s+", " ", compiled).strip() == re.sub(r"\s+", " ", match.group()).strip()
    )
    assert "state" not in table.c and "receipt" not in table.c


def test_admission_migration_retains_native_sequence_task_cap_and_atomic_counter_guards() -> None:
    text = ddl()
    for part in (
        "used>=4",
        "actual>=3",
        "actual+1",
        "DEFERRABLE INITIALLY DEFERRED",
        "AFTER UPDATE OF attempt_count",
        "BEFORE UPDATE OR DELETE",
        "capability-attempt-task:",
        "r.closed_at IS NULL",
        "current_generation",
        "admitted_by",
    ):
        assert part in text
