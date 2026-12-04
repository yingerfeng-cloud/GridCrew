"""Offline model/migration consistency; native PostgreSQL execution remains deferred."""

import ast
import re
from pathlib import Path
from typing import cast

from gridcrew_persistence.document_transport_models import DocumentTransportRecord
from sqlalchemy import Table
from sqlalchemy.dialects.postgresql.base import PGDialect
from sqlalchemy.schema import CreateTable


def ddl() -> str:
    tree = ast.parse(Path("migrations/versions/0043_m3_document_transport.py").read_text())
    value = next(
        ast.literal_eval(n.value)
        for n in tree.body
        if isinstance(n, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "DDL" for t in n.targets)
    )
    assert isinstance(value, str)
    return value


def test_transport_model_and_migration_have_same_scoped_source_graph() -> None:
    table = cast(Table, DocumentTransportRecord.__table__)
    assert len(table.foreign_key_constraints) == 9
    assert all(f.column_keys[0] == "tenant_id" for f in table.foreign_key_constraints)
    compiled = str(CreateTable(table).compile(dialect=PGDialect()))  # type: ignore[no-untyped-call]
    saved = re.search(r"CREATE TABLE document_transport_observations\s*\(.*?\n\)", ddl(), re.S)
    assert saved is not None
    assert re.sub(r"\s+", " ", compiled).strip() == re.sub(r"\s+", " ", saved.group()).strip()
    assert "state" not in table.c and "status" not in table.c


def test_transport_and_result_commit_together_as_immutable_facts_without_task_updates() -> None:
    value = ddl()
    for text in (
        "DEFERRABLE INITIALLY DEFERRED",
        "BEFORE UPDATE OR DELETE",
        "document result and HTTP proof must commit together",
        "sent.checksum",
        "result.output_checksum",
        "server_receipt_id",
        "l.status",
        "scan_status='clean'",
        "document HTTP observation is immutable",
    ):
        assert text in value
    assert "UPDATE tasks" not in value and "UPDATE activity_operations" not in value
