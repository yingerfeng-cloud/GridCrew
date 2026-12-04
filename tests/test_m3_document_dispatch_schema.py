"""Offline graph/schema consistency; native PostgreSQL remains deferred."""

import ast
import re
from pathlib import Path
from typing import cast

from gridcrew_persistence.document_tool_dispatch_models import DocumentToolDispatchRecord
from sqlalchemy import Table
from sqlalchemy.dialects.postgresql.base import PGDialect
from sqlalchemy.schema import CreateTable


def ddl() -> str:
    tree = ast.parse(Path("migrations/versions/0042_m3_document_dispatches.py").read_text())
    value = next(
        ast.literal_eval(n.value)
        for n in tree.body
        if isinstance(n, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "DDL" for t in n.targets)
    )
    assert isinstance(value, str)
    return value


def test_document_dispatch_orm_matches_migration_and_sources_are_tenant_scoped() -> None:
    table = cast(Table, DocumentToolDispatchRecord.__table__)
    assert len(table.foreign_key_constraints) == 4
    assert all(f.column_keys[0] == "tenant_id" for f in table.foreign_key_constraints)
    compiled = str(CreateTable(table).compile(dialect=PGDialect()))  # type: ignore[no-untyped-call]
    saved = re.search(r"CREATE TABLE document_tool_dispatches\s*\(.*?\n\)", ddl(), re.S)
    assert saved is not None
    assert re.sub(r"\s+", " ", compiled).strip() == re.sub(r"\s+", " ", saved.group()).strip()
    assert "state" not in table.c and "status" not in table.c


def test_document_dispatch_guards_bind_real_environment_and_connector_without_task_updates() -> (
    None
):
    value = ddl()
    for text in (
        "BEFORE UPDATE OR DELETE",
        "connector_environment_bindings",
        "connector_versions",
        "environment_body",
        "release_body",
        "task-document:",
        "admitted.snapshot",
        "document Tool result requires its actual dispatch",
        "target_checksum",
    ):
        assert text in value
    assert "UPDATE tasks" not in value and "UPDATE activity_operations" not in value
