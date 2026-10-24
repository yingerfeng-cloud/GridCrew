"""Execute actual claim predicates over explicit SQLite selection fixtures.

This tests transport isolation, not PostgreSQL leases, valid evaluation graphs,
authorization or Temporal execution; those remain independent runtime gates.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from gridcrew_persistence.dispatch import SqlTemporalDispatchStore
from gridcrew_persistence.evaluation_dispatch_scope import EvaluationDispatchScope
from gridcrew_persistence.evaluation_workflow import SqlEvaluationWorkflowIntents
from gridcrew_persistence.models import TemporalDispatchRecord, WorkflowExecutionChain
from gridcrew_persistence.task_commands import SqlTaskCommandStore
from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


class Capture:
    """Only transaction/row-result boundaries are doubled; retain the production SELECT."""

    query: Any

    def __call__(self) -> "Capture":
        return self

    def begin(self) -> "Capture":
        return self

    async def __aenter__(self) -> "Capture":
        return self

    async def __aexit__(self, *_: object) -> None:
        pass

    async def scalars(self, query: Any) -> Any:
        self.query = query
        return SimpleNamespace(all=lambda: [])

    execute = scalars

    async def flush(self) -> None:
        pass


@pytest.mark.parametrize("selection", ["start", "command", "root", "close"])
@pytest.mark.parametrize("scope_kind", ["selected", "other_tenant", "missing_run", "default"])
async def test_original_claim_and_close_queries_select_only_original_run_members(
    selection: str,
    scope_kind: str,
) -> None:
    tenant, other_tenant, run, old_run = (uuid4() for _ in range(4))
    current, previous = uuid4(), uuid4()
    current_command, previous_command, foreign_command = (uuid4() for _ in range(3))
    approval = uuid4()
    now = datetime.now(UTC)
    scope = (
        None
        if scope_kind == "default"
        else EvaluationDispatchScope(
            other_tenant if scope_kind == "other_tenant" else tenant,
            uuid4() if scope_kind == "missing_run" else run,
        )
    )
    capture = Capture()
    sessions = cast(async_sessionmaker[AsyncSession], capture)
    if selection == "start":
        assert (
            await SqlTemporalDispatchStore(sessions, evaluation_scope=scope).claim_starts(
                worker_id="selected-evaluation",
                now=now,
                lease_duration=timedelta(seconds=30),
                batch_size=20,
            )
            == ()
        )
    elif selection == "command":
        assert (
            await SqlTaskCommandStore(sessions, evaluation_scope=scope).claim_updates(
                worker_id="selected-evaluation",
                now=now,
                lease_duration=timedelta(seconds=30),
                batch_size=20,
            )
            == ()
        )
    elif selection == "root":
        assert (
            await SqlEvaluationWorkflowIntents(sessions, evaluation_scope=scope).claim(
                "selected-evaluation",
                now,
                timedelta(seconds=30),
                20,
            )
            == ()
        )
    else:
        assert (
            await SqlTemporalDispatchStore(sessions, evaluation_scope=scope).open_executions(
                limit=20
            )
            == ()
        )

    engine = create_engine("sqlite://")
    try:
        with engine.begin() as c:
            for ddl in (
                "CREATE TABLE evaluation_case_tasks (tenant_id TEXT, run_id TEXT, task_id TEXT)",
                "CREATE TABLE task_commands (tenant_id TEXT, task_id TEXT, command_id TEXT)",
                "CREATE TABLE temporal_dispatch_records (id TEXT,tenant_id TEXT,kind TEXT,"
                "target_id TEXT,command_id TEXT,status TEXT,available_at TEXT,created_at TEXT,"
                "lease_expires_at TEXT)",
                "CREATE TABLE workflow_execution_chains (tenant_id TEXT,task_id TEXT,"
                "current_generation INTEGER,workflow_type TEXT)",
                "CREATE TABLE workflow_execution_runs (tenant_id TEXT,task_id TEXT,"
                "run_generation INTEGER,close_status TEXT,last_reconcile_attempt_at TEXT,"
                "started_at TEXT)",
            ):
                c.exec_driver_sql(ddl)
            for t, r, task in ((tenant, run, current), (tenant, old_run, previous)):
                c.exec_driver_sql(
                    "INSERT INTO evaluation_case_tasks VALUES (?,?,?)", (t.hex, r.hex, task.hex)
                )
            # Includes an approval command whose dispatch target is deliberately not a Task ID.
            for t, task, command in (
                (tenant, current, current_command),
                (tenant, previous, previous_command),
                (other_tenant, current, foreign_command),
            ):
                c.exec_driver_sql(
                    "INSERT INTO task_commands VALUES (?,?,?)", (t.hex, task.hex, command.hex)
                )
            ids: list[UUID] = []
            for t, task, command, target_run in (
                (tenant, current, current_command, run),
                (tenant, previous, previous_command, old_run),
                (other_tenant, current, foreign_command, run),
            ):
                identity = uuid4()
                ids.append(identity)
                target = (
                    approval
                    if selection == "command"
                    else target_run
                    if selection == "root"
                    else task
                )
                kind = (
                    "update"
                    if selection == "command"
                    else "evaluation"
                    if selection == "root"
                    else "start"
                )
                c.exec_driver_sql(
                    "INSERT INTO temporal_dispatch_records VALUES (?,?,?,?,?,'pending',?,?,NULL)",
                    (
                        identity.hex,
                        t.hex,
                        kind,
                        target.hex,
                        command.hex,
                        "2000-01-01",
                        "2000-01-01",
                    ),
                )
                c.exec_driver_sql(
                    "INSERT INTO workflow_execution_chains "
                    "VALUES (?,?,1,'DigitalEmployeeTaskWorkflow')",
                    (t.hex, task.hex),
                )
                c.exec_driver_sql(
                    "INSERT INTO workflow_execution_runs VALUES (?,?,1,NULL,NULL,?)",
                    (t.hex, task.hex, "2000-01-01"),
                )
            before = c.exec_driver_sql("SELECT * FROM temporal_dispatch_records ORDER BY id").all()
            column = (
                WorkflowExecutionChain.task_id
                if selection == "close"
                else TemporalDispatchRecord.id
            )
            values = c.execute(capture.query.with_only_columns(column)).scalars().all()
            expected = [current, previous, current] if selection == "close" else ids
            if scope_kind == "selected":
                expected = expected[:1]
            elif scope_kind == "other_tenant":
                # Root selection uses the exact pair; case Tasks/commands also
                # require that tenant's original assignment, which is absent.
                expected = ids[-1:] if selection == "root" else []
            elif scope_kind == "missing_run":
                expected = []
            assert sorted(values) == sorted(expected)
            assert (
                c.exec_driver_sql("SELECT * FROM temporal_dispatch_records ORDER BY id").all()
                == before
            )
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    "tenant,run", [(UUID(int=0), uuid4()), (uuid4(), UUID(int=0)), ("not-an-identity", uuid4())]
)
def test_scope_refuses_incomplete_or_untyped_identity(tenant: Any, run: UUID) -> None:
    with pytest.raises(ValueError, match="non-nil"):
        EvaluationDispatchScope(tenant, run)
