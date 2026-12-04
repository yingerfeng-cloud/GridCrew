"""Offline schema and ledger purpose probes; no PostgreSQL execution claimed."""

import ast
import io
import re
from collections.abc import Callable
from pathlib import Path
from typing import cast
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from gridcrew_application import ActorContext, AuthenticationMethod, InvalidMutation
from gridcrew_domain import ActorType
from gridcrew_persistence.model_budget import BudgetGrant, _scope
from gridcrew_persistence.model_calibration_models import (
    ModelCalibrationReceipt,
    ModelCalibrationRun,
    ModelCalibrationSend,
    ModelCalibrationStop,
    ModelCalibrationTask,
)
from gridcrew_persistence.models import ActivityOperation, Task
from sqlalchemy.dialects.postgresql.base import PGDialect
from sqlalchemy.engine.interfaces import Dialect
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.schema import CreateTable

ROOT = Path(__file__).resolve().parents[1]


def migration_literal(name: str, variable: str) -> str:
    tree = ast.parse((ROOT / "migrations/versions" / name).read_text())
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == variable for target in node.targets
        ):
            value = ast.literal_eval(node.value)
            assert isinstance(value, str)
            return value
    raise AssertionError("migration SQL literal absent")


def test_calibration_migration_preserves_original_counter_and_settlement_guards() -> None:
    original = migration_literal("0023_m3_model_budget.py", "GUARDS")
    upgrade = migration_literal("0053_m3_calibration_budget.py", "UPGRADE")
    downgrade = migration_literal("0053_m3_calibration_budget.py", "DOWNGRADE")
    start = original.index("CREATE FUNCTION gridcrew_budget_consistency()")
    end = original.index("\nEND $$;", start) + len("\nEND $$;")
    old_function = original[start:end].replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1)
    # Only the operation-purpose clause changes. Every four-account, counter and
    # settlement-history predicate remains byte-for-byte the reviewed SQL.
    tail = "           OR o.request_hash <> r.request_hash"
    assert upgrade[upgrade.index(tail) :].rstrip() == old_function[old_function.index(tail) :]
    assert downgrade.rstrip().endswith(old_function)
    assert "calibration budget history prevents downgrade" in downgrade
    for relation in (
        "model_calibration_runs",
        "model_calibration_tasks",
        "model_budget_task_bindings",
        "model_budget_reservation_accounts",
    ):
        assert relation in upgrade
    assert "o.operation_type = 'model_call'" in upgrade
    assert "o.operation_type = 'model_calibration'" in upgrade
    assert "cp.checksum = o.request_hash" in upgrade
    assert "r.amount = 1" in upgrade


class ScopeSession:
    def __init__(self, task: Task) -> None:
        self.task = task

    async def scalar(self, query: object) -> Task:
        return self.task


def scope_fixture() -> tuple[ScopeSession, ActivityOperation, BudgetGrant]:
    tenant, task_id, organization, workspace = (uuid4() for _ in range(4))
    task = Task(
        id=task_id,
        tenant_id=tenant,
        organization_id=organization,
        workspace_id=workspace,
        employee_release_id=uuid4(),
    )
    operation = ActivityOperation(tenant_id=tenant, operation_id=uuid4(), task_id=task_id)
    context = ActorContext(
        uuid4(),
        ActorType.HUMAN,
        AuthenticationMethod.BROWSER_SESSION,
        tenant,
        uuid4(),
        correlation_id="software",
        trace_id="software",
    )
    return (
        ScopeSession(task),
        operation,
        BudgetGrant(context, tuple(uuid4() for _ in range(4)), organization, workspace, ()),
    )


def test_calibration_tables_reference_original_task_evidence_and_single_send() -> None:
    models = (
        ModelCalibrationRun,
        ModelCalibrationTask,
        ModelCalibrationSend,
        ModelCalibrationReceipt,
        ModelCalibrationStop,
    )
    dialect = cast(Callable[[], Dialect], PGDialect)()
    sql = "\n".join(
        str(CreateTable(m.metadata.tables[m.__tablename__]).compile(dialect=dialect))
        for m in models
    )
    assert "REFERENCES tasks" in sql and "REFERENCES evidence" in sql
    assert "uq_calibration_probe_send" in sql and "number BETWEEN 1 AND 4" in sql
    assert "uq_calibration_target" in sql
    assert "next_run_at" not in sql and "retry_count" not in sql


def test_migration_is_offline_reproducible_and_retains_original_dispatch_kinds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "GRIDCREW_DATABASE_URL", "postgresql+asyncpg://unused:unused@127.0.0.1/unused"
    )
    config = Config(ROOT / "migrations/alembic.ini")
    output = io.StringIO()
    config.output_buffer = output
    command.upgrade(config, "0051_m3_schedule_occurrence:head", sql=True)
    sql = output.getvalue()
    assert "0052_m3_model_calibration" in sql and "CREATE TABLE model_calibration_runs" in sql
    # Five original calibration tables plus the immutable sandbox binding added by 0085.
    # Match the actual protected table set, so a lost guard cannot hide behind a total count.
    immutable_tables = re.findall(
        r"CREATE TRIGGER \w+ BEFORE UPDATE OR DELETE ON\s+(\w+)\s+"
        r"FOR EACH ROW EXECUTE FUNCTION gridcrew_reject_immutable_row\(\);",
        sql,
    )
    assert len(immutable_tables) == 6
    assert set(immutable_tables) == {
        "model_calibration_runs",
        "model_calibration_tasks",
        "model_calibration_sends",
        "model_calibration_receipts",
        "model_calibration_stops",
        "sandbox_task_bindings",
    }
    normalized = re.sub(r"\s+", " ", sql)
    assert normalized.count("EXECUTE FUNCTION gridcrew_calibration_graph()") == 5
    assert "DEFERRABLE INITIALLY DEFERRED" in sql
    for kind in (
        "start",
        "update",
        "signal",
        "schedule_control",
        "evaluation",
        "publication",
        "calibration",
    ):
        assert "'" + kind + "'" in sql
    source = Path("migrations/versions/0052_m3_model_calibration.py").read_text()
    assert "calibration history prevents destructive downgrade" in source
    assert "gridcrew_m3_canonical_json" in source


async def test_calibration_budget_scope_uses_actual_task_without_fabricating_normal_call() -> None:
    session, operation, grant = scope_fixture()
    operation.operation_type, operation.target_type, operation.target_id = (
        "model_calibration",
        "task",
        session.task.id,
    )
    await _scope(cast(AsyncSession, session), operation, grant)


@pytest.mark.parametrize("target_type,target_id", [("employee_release", None), ("task", "other")])
async def test_calibration_budget_cannot_borrow_release_or_another_task(
    target_type: str, target_id: str | None
) -> None:
    session, operation, grant = scope_fixture()
    operation.operation_type = "model_calibration"
    operation.target_type = target_type
    operation.target_id = session.task.employee_release_id if target_id is None else uuid4()
    with pytest.raises(InvalidMutation):
        await _scope(cast(AsyncSession, session), operation, grant)
