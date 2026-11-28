"""Offline publication schema compatibility; actual PostgreSQL execution remains paused."""

import ast
from collections.abc import Callable
from importlib import import_module
from pathlib import Path
from typing import Any, cast

from alembic.config import Config
from alembic.script import ScriptDirectory
from gridcrew_persistence.assembly_models import EvaluationGateDecision
from gridcrew_persistence.employee_publication_models import EmployeePublicationOperation
from gridcrew_persistence.models import TemporalDispatchRecord
from sqlalchemy import CheckConstraint, Table
from sqlalchemy.dialects.postgresql.base import PGDialect
from sqlalchemy.engine.interfaces import Dialect
from sqlalchemy.schema import CreateIndex, CreateTable


def migration() -> dict[str, Any]:
    tree = ast.parse(Path("migrations/versions/0047_m3_employee_publication.py").read_text())
    return {
        t.id: ast.literal_eval(n.value)
        for n in tree.body
        if isinstance(n, ast.Assign)
        for t in n.targets
        if isinstance(t, ast.Name)
    }


def test_publication_is_linear_and_owns_no_second_task_or_execution_state_table() -> None:
    m = migration()
    chain = ScriptDirectory.from_config(Config("migrations/alembic.ini"))
    assert len(chain.get_heads()) == 1
    assert m["revision"] in {r.revision for r in chain.walk_revisions()}
    assert m["down_revision"] == "0046_m3_evaluation_workflow"
    ddl = m["DDL"]
    assert ddl.count("CREATE TABLE") == 1 and "CREATE TABLE employee_publication_operations" in ddl
    table = cast(Table, EmployeePublicationOperation.__table__)
    assert "status" not in table.c and "task_id" not in table.c
    sql = str(CreateTable(table).compile(dialect=cast(Callable[[], Dialect], PGDialect)()))
    assert "FOREIGN KEY(tenant_id, employee_id, release_id)" in sql
    assert "REFERENCES employee_releases (tenant_id, digital_employee_id, id)" in sql


def test_existing_transport_has_one_unique_publication_owner_and_original_source_guard() -> None:
    m = migration()
    table = cast(Table, TemporalDispatchRecord.__table__)
    index = next(i for i in table.indexes if i.name == "uq_temporal_publication_operation")
    sql = str(CreateIndex(index).compile(dialect=cast(Callable[[], Dialect], PGDialect)()))
    assert "".join(sql.split()).lower() in "".join(m["DDL"].split()).lower()
    assert "publication_operation_native_intent" in m["DDL"]
    assert "OLD.acknowledged_run_id IS NOT NULL" in m["DDL"]
    assert "another transport command cannot become publication" in m["DDL"]


def test_pending_history_is_preserved_and_passed_gates_require_scoped_original_sources() -> None:
    table = cast(Table, EvaluationGateDecision.__table__)
    check = next(
        c
        for c in table.constraints
        if isinstance(c, CheckConstraint) and c.name == "ck_evaluation_gate_publication_source"
    )
    assert "decision='pending'" in str(check.sqltext)
    assert "source IS NOT NULL" in str(check.sqltext)
    link = next(
        c
        for c in table.foreign_key_constraints
        if c.name == "fk_evaluation_gate_publication_operation"
    )
    assert link.column_keys == [
        "tenant_id",
        "employee_id",
        "release_id",
        "publication_operation_id",
    ]
    ddl = migration()["DDL"]
    assert "result_id=r.id)<>180" in ddl
    assert "status='passed')<>3" in ddl
    assert "same_as_current_sources" in ddl
    assert "a.held_amount<>0" in ddl
    assert "a.settled_amount>a.limit_amount" in ddl
    assert "CASE WHEN a.kind='total' THEN 500 ELSE 100 END" in ddl


def test_retained_baseline_keeps_the_other_original_publication_gates() -> None:
    repair = import_module("migrations.versions.0152_m3_published_baseline_gate")
    before, after = repair.PRIOR.updated_body(), repair.updated_body()
    earlier, later = before.split(repair.ORIGINAL)
    assert after.startswith(earlier) and after.endswith(later)
    condition = after[len(earlier) : -len(later)]
    assert "IS DISTINCT FROM" in condition and "AND NOT COALESCE" in condition
    assert "p.id=previous" in condition and "g.decision='passed'" in condition
    assert (
        "g.source_checksum=NEW.source#>>'{comparison,baseline_publication,proof_checksum}'"
        in condition
    )
    assert "g.source->'evaluation'=NEW.source#>'{comparison,baseline}'" in condition


def test_gate_publication_audit_and_outbox_are_deferred_atomic_and_history_refuses_downgrade() -> (
    None
):
    m = migration()
    assert "CREATE CONSTRAINT TRIGGER publication_atomic_receipt" in m["DDL"]
    assert "DEFERRABLE INITIALLY DEFERRED" in m["DDL"]
    assert "e.payload->'result'=a.after_summary" in m["DDL"]
    assert "publication gate, fact, audit and Outbox must commit atomically" in m["DDL"]
    assert "publication history exists; use a forward repair" in m["DOWNGRADE_DDL"]
    assert (
        "REVOKE UPDATE,DELETE ON evaluation_gate_decisions,employee_release_publications"
        in m["DDL"]
    )
