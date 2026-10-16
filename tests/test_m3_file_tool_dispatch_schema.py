"""Offline schema graph consistency; not PostgreSQL execution acceptance."""

import ast
import re
from pathlib import Path
from typing import cast

from gridcrew_persistence.file_tool_dispatch_models import FileToolDispatchRecord
from sqlalchemy import Table, UniqueConstraint
from sqlalchemy.dialects.postgresql.base import PGDialect
from sqlalchemy.schema import CreateTable


def ddl() -> str:
    tree = ast.parse(Path("migrations/versions/0041_m3_file_tool_dispatches.py").read_text())
    value = next(
        ast.literal_eval(n.value)
        for n in tree.body
        if isinstance(n, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "DDL" for t in n.targets)
    )
    assert isinstance(value, str)
    return value


def test_native_dispatch_has_scoped_sources_and_saved_ddl_matches_orm() -> None:
    table = cast(Table, FileToolDispatchRecord.__table__)
    links = table.foreign_key_constraints
    assert len(links) == 4 and all(fk.column_keys[0] == "tenant_id" for fk in links)
    assert any(
        u.columns.keys() == ["tenant_id", "attempt_id"]
        for u in table.constraints
        if isinstance(u, UniqueConstraint)
    )
    compiled = str(CreateTable(table).compile(dialect=PGDialect()))  # type: ignore[no-untyped-call]
    saved = re.search(r"CREATE TABLE file_tool_dispatches\s*\(.*?\n\)", ddl(), re.S)
    assert saved is not None
    assert re.sub(r"\s+", " ", compiled).strip() == re.sub(r"\s+", " ", saved.group()).strip()
    assert "state" not in table.c and "status" not in table.c


def test_dispatch_is_immutable_and_file_result_requires_concrete_dispatch_graph() -> None:
    value = ddl()
    for text in (
        "BEFORE UPDATE OR DELETE",
        "admitted.snapshot",
        "operation.attempt_count",
        "root.parent_skill_run_id",
        "file Tool result requires its actual dispatch",
        "d.body->>'parameter_checksum'=NEW.body->>'parameter_checksum'",
        "NEW.body->'native_attempt'",
        "owner_token_digest",
        "jsonb_typeof(body->'parameter_checksum') IS DISTINCT FROM 'string'",
    ):
        assert text in value
    assert "UPDATE tasks" not in value and "UPDATE activity_operations" not in value
