"""Offline immutable result model/DDL consistency; PostgreSQL execution remains deferred."""

import ast
import re
from pathlib import Path
from typing import cast

import pytest
from gridcrew_persistence.capability_result_models import SkillRunResult, ToolCallResult
from sqlalchemy import Table
from sqlalchemy.dialects.postgresql.base import PGDialect
from sqlalchemy.schema import CreateTable


def ddl() -> str:
    tree = ast.parse(Path("migrations/versions/0040_m3_capability_results.py").read_text())
    value = next(
        ast.literal_eval(n.value)
        for n in tree.body
        if isinstance(n, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "DDL" for t in n.targets)
    )
    assert isinstance(value, str)
    return value


@pytest.mark.parametrize(
    "model,parent", [(SkillRunResult, "skill_runs"), (ToolCallResult, "tool_calls")]
)
def test_result_facts_have_scoped_actual_sources_and_match_saved_migration(
    model: type[SkillRunResult] | type[ToolCallResult], parent: str
) -> None:
    table = cast(Table, model.__table__)
    links = {fk.name: fk for fk in table.foreign_key_constraints}
    assert len(links) == 7 and all(fk.column_keys[0] == "tenant_id" for fk in links.values())
    assert {
        e.target_fullname.split(".")[0] for e in links[f"fk_{table.name}_registration"].elements
    } == {parent}
    compiled = str(CreateTable(table).compile(dialect=PGDialect()))  # type: ignore[no-untyped-call]
    saved = re.search(r"CREATE TABLE " + table.name + r"\s*\(.*?\n\)", ddl(), re.S)
    assert saved is not None
    assert re.sub(r"\s+", " ", compiled).strip() == re.sub(r"\s+", " ", saved.group()).strip()
    assert "state" not in table.c and "status" not in table.c


def test_protected_evidence_and_result_graph_commit_together_without_task_transitions() -> None:
    value = ddl()
    for text in (
        "capability_execution_result_v1",
        "verification_details=body",
        "admitted.snapshot",
        "scan_status='clean'",
        "l.status",
        "parent_skill_run_id",
        "DEFERRABLE INITIALLY DEFERRED",
        "BEFORE UPDATE OR DELETE",
        "cannot reclassify",
        "must commit together",
    ):
        assert text in value
    assert "UPDATE tasks" not in value and "UPDATE activity_operations" not in value
