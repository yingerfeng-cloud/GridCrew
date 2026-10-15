"""Offline model/migration shape only; native constraints remain unverified."""

import ast
import re
from pathlib import Path
from typing import cast

import pytest
from gridcrew_persistence.capability_models import SkillRun, ToolCall
from sqlalchemy import Table
from sqlalchemy.dialects.postgresql.base import PGDialect
from sqlalchemy.schema import CreateTable


def ddl() -> str:
    tree = ast.parse(Path("migrations/versions/0037_m3_capability_registrations.py").read_text())
    value = next(
        ast.literal_eval(n.value)
        for n in tree.body
        if isinstance(n, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "DDL" for t in n.targets)
    )
    assert isinstance(value, str)
    return value


@pytest.mark.parametrize(
    "model,version_table", [(SkillRun, "skill_versions"), (ToolCall, "tool_versions")]
)
def test_each_semantic_run_has_its_own_scoped_version_and_source_graph(
    model: type[SkillRun] | type[ToolCall], version_table: str
) -> None:
    table = cast(Table, model.__table__)
    links = {fk.name: fk for fk in table.foreign_key_constraints}
    assert len(links) == 7
    assert all(next(iter(link.column_keys)) == "tenant_id" for link in links.values())
    assert {
        element.target_fullname.split(".")[0]
        for element in links[f"fk_{table.name}_version"].elements
    } == {version_table}
    assert set(table.c.keys()) == {
        "id",
        "tenant_id",
        "task_id",
        "release_id",
        "organization_id",
        "workspace_id",
        "operation_id",
        "decision_evidence_id",
        "capability_id",
        "capability_version",
        "request_hash",
        "snapshot",
        "created_by",
        "created_at",
    }
    expected = str(CreateTable(table).compile(dialect=PGDialect()))  # type: ignore[no-untyped-call]
    actual = re.search(r"CREATE TABLE " + table.name + r"\s*\(.*?\n\)", ddl(), re.S)
    assert actual is not None
    assert re.sub(r"\s+", " ", expected).strip() == re.sub(r"\s+", " ", actual.group()).strip()
    assert f"trg_{table.name}_guard BEFORE UPDATE OR DELETE" in ddl()
    assert f"trg_{table.name}_graph BEFORE INSERT" in ddl()


def test_graph_requires_original_verified_decision_task_and_capability_checksum() -> None:
    value = ddl()
    for token in (
        "agent_decision_validation_v1",
        "checked_candidate",
        "version_checksum",
        "e.verification_status='verified'",
        "e.verification_details->'identity'",
        "NEW.release_id",
        "NEW.created_by",
        "OLD.request_hash",
        "cannot reclassify an operation",
    ):
        assert token in value
    assert "CREATE TABLE capability" not in value
    assert "CREATE TABLE skill_runs" in value and "CREATE TABLE tool_calls" in value
