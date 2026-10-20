"""Offline native transport schema checks; PostgreSQL execution remains deferred."""

import ast
from pathlib import Path
from typing import Any, cast

from alembic.config import Config
from alembic.script import ScriptDirectory
from gridcrew_persistence.models import TemporalDispatchRecord
from sqlalchemy import CheckConstraint, Table
from sqlalchemy.dialects.postgresql.base import PGDialect
from sqlalchemy.schema import CreateIndex


def migration() -> dict[str, Any]:
    tree = ast.parse(Path("migrations/versions/0046_m3_evaluation_workflow.py").read_text())
    return {
        t.id: ast.literal_eval(n.value)
        for n in tree.body
        if isinstance(n, ast.Assign)
        for t in n.targets
        if isinstance(t, ast.Name)
    }


def test_existing_transport_kind_and_unique_run_index_match_new_linear_migration() -> None:
    m = migration()
    chain = ScriptDirectory.from_config(Config("migrations/alembic.ini"))
    assert len(chain.get_heads()) == 1
    assert m["revision"] in {r.revision for r in chain.walk_revisions()}
    assert m["down_revision"] == "0045_m3_evaluation_results"
    table = cast(Table, TemporalDispatchRecord.__table__)
    constraint = next(
        c
        for c in table.constraints
        if isinstance(c, CheckConstraint) and c.name == "ck_temporal_dispatch_kind"
    )
    assert "evaluation" in str(constraint.sqltext)
    index = next(i for i in table.indexes if i.name == "uq_temporal_evaluation_run")
    compiled = str(CreateIndex(index).compile(dialect=PGDialect()))  # type: ignore[no-untyped-call]
    assert "".join(compiled.split()) in "".join(m["DDL"].split())
    assert "CREATE TABLE" not in m["DDL"]


def test_new_run_has_deferred_intent_guard_and_original_command_history_cannot_be_rewritten() -> (
    None
):
    m = migration()
    ddl = m["DDL"]
    assert "DEFERRABLE INITIALLY DEFERRED" in ddl
    assert "NEW.payload-ARRAY" in ddl and "original scoped Run" in ddl
    assert "OLD.kind='evaluation'" in ddl and "NEW.kind='evaluation'" in ddl
    assert "OLD.acknowledged_run_id IS NOT NULL" in ddl
    assert "history exists; use a forward repair" in m["DOWNGRADE_DDL"]
