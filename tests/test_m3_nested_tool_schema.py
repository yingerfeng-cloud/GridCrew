"""Offline migration consistency; native PostgreSQL constraints have not been exercised."""

import ast
import re
from pathlib import Path
from typing import cast

from gridcrew_persistence.capability_attempt_models import ToolCallAttempt
from gridcrew_persistence.capability_models import ToolCall
from sqlalchemy import CheckConstraint, Table


def source(path: str, name: str = "DDL") -> str:
    tree = ast.parse(Path("migrations/versions/" + path).read_text())
    value = next(
        ast.literal_eval(n.value)
        for n in tree.body
        if isinstance(n, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == name for t in n.targets)
    )
    assert isinstance(value, str)
    return value


def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def test_incremental_parent_columns_are_nullable_scoped_and_not_a_second_ledger() -> None:
    root, attempt = cast(Table, ToolCall.__table__), cast(Table, ToolCallAttempt.__table__)
    ddl = source("0039_m3_nested_tools.py")
    for table, names, fk_name, parent in (
        (
            root,
            ("parent_skill_run_id", "tool_slot", "native_request_hash"),
            "fk_tool_calls_parent_skill",
            "skill_runs",
        ),
        (attempt, ("parent_skill_attempt_id",), "fk_tool_attempts_parent_skill", "skill_attempts"),
    ):
        assert all(table.c[n].nullable and "ADD COLUMN " + n in ddl for n in names)
        fk = next(f for f in table.foreign_key_constraints if f.name == fk_name)
        assert list(fk.column_keys) == ["tenant_id", names[0]]
        assert {e.target_fullname.split(".")[0] for e in fk.elements} == {parent}
    guard = next(
        c
        for c in root.constraints
        if isinstance(c, CheckConstraint) and c.name == "ck_tool_calls_parent_binding"
    )
    assert "native_request_hash IS NOT NULL" in str(guard.sqltext)
    assert "length(tool_slot)>0" in str(guard.sqltext)
    assert "CREATE TABLE" not in ddl and "DROP TRIGGER" not in ddl


def test_downgrade_preserves_exact_previous_functions_and_refuses_existing_history() -> None:
    previous = source("0039_m3_nested_tools.py", "PREVIOUS_FUNCTIONS")
    for file, function in (
        ("0037_m3_capability_registrations.py", "gridcrew_capability_registration_graph"),
        ("0038_m3_capability_attempts.py", "gridcrew_capability_attempt_graph"),
    ):
        match = re.search(r"CREATE FUNCTION " + function + r"\(\).*?END \$\$;", source(file), re.S)
        assert match is not None
        assert normalize(
            match.group().replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1)
        ) in normalize(previous)
    assert (
        "capability history prevents nested binding downgrade"
        in Path("migrations/versions/0039_m3_nested_tools.py").read_text()
    )


def test_original_source_graph_and_existing_task_budget_are_extended_in_place() -> None:
    ddl = source("0039_m3_nested_tools.py")
    old = source("0037_m3_capability_registrations.py")
    old_body = old[
        old.index("    IF kind='skill' THEN") : old.index(
            "CREATE FUNCTION gridcrew_capability_registration_guard"
        )
    ]
    assert normalize(old_body) in normalize(ddl)
    for part in (
        "used>=4",
        "actual>=3",
        "actual+1",
        "capability-attempt-task:",
        "r.closed_at IS NULL",
        "COALESCE(registration.native_request_hash,registration.request_hash)",
        "p.snapshot=NEW.snapshot",
        "p.checksum=NEW.checksum",
        "parent.snapshot",
        "d->>'binding_id'=NEW.tool_slot",
        "o.state='claimed'",
    ):
        assert part in ddl
