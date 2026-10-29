"""Real SQL selection and native-observer logic; SQLite/async/native boundaries are ports."""

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import pytest
from gridcrew_dispatcher.observation import ExecutionObserver
from gridcrew_persistence.evaluation_dispatch_scope import DispatchScope, EvaluationDispatchScope
from gridcrew_persistence.observation import SqlExecutionObservationReader
from gridcrew_persistence.sandbox_dispatch_scope import SandboxDispatchScope
from gridcrew_temporal_workflows import TASK_WORKFLOW_NAME, TASK_WORKFLOW_TASK_QUEUE
from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.sql.elements import TextClause
from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.service import RPCError, RPCStatusCode


class ObservationSqlPort:
    """Only PostgreSQL setup/clock and async boundaries are doubled; run SELECT is real."""

    def __init__(self) -> None:
        self.engine = create_engine("sqlite://")
        self.connection = self.engine.connect()
        self.now = datetime(2026, 10, 29, 8, tzinfo=UTC)
        self.tenant, self.other_tenant = UUID(int=1), UUID(int=2)
        self.task, self.run = UUID(int=100), uuid4()
        for ddl in (
            "CREATE TABLE workflow_execution_chains (tenant_id TEXT,task_id TEXT,"
            "namespace TEXT,workflow_id TEXT,current_run_id TEXT,workflow_type TEXT)",
            "CREATE TABLE workflow_execution_runs (tenant_id TEXT,task_id TEXT,run_id TEXT,"
            "run_generation INTEGER,close_status TEXT,closed_at TEXT)",
            "CREATE TABLE execution_projections (tenant_id TEXT,task_id TEXT,"
            "run_generation INTEGER,run_sequence INTEGER)",
            "CREATE TABLE sandbox_task_bindings (tenant_id TEXT,task_id TEXT)",
            "CREATE TABLE evaluation_case_tasks (tenant_id TEXT,run_id TEXT,task_id TEXT)",
        ):
            self.connection.exec_driver_sql(ddl)
        # Old unknown Runs sort before the selected Task and must be filtered before LIMIT.
        for tenant, task in [
            *((self.tenant, UUID(int=i)) for i in range(1, 25)),
            (self.tenant, self.task),
            (self.other_tenant, self.task),
        ]:
            workflow_id = f"unit-{tenant.hex}-{task.hex}"
            run_id = f"run-{workflow_id}"
            self.connection.exec_driver_sql(
                "INSERT INTO workflow_execution_chains VALUES (?,?, 'unit',?,?,?)",
                (tenant.hex, task.hex, workflow_id, run_id, TASK_WORKFLOW_NAME),
            )
            self.connection.exec_driver_sql(
                "INSERT INTO workflow_execution_runs VALUES (?,?,?,1,NULL,NULL)",
                (tenant.hex, task.hex, run_id),
            )
        self.connection.exec_driver_sql(
            "INSERT INTO sandbox_task_bindings VALUES (?,?)", (self.tenant.hex, self.task.hex)
        )
        self.connection.exec_driver_sql(
            "INSERT INTO evaluation_case_tasks VALUES (?,?,?)",
            (self.tenant.hex, self.run.hex, self.task.hex),
        )
        self.statements: list[str] = []

    def connect(self) -> "ObservationSqlPort":
        return self

    async def __aenter__(self) -> "ObservationSqlPort":
        return self

    async def __aexit__(self, *_: object) -> None:
        pass

    async def execution_options(self, *, isolation_level: str) -> None:
        assert isolation_level == "REPEATABLE READ"

    async def scalar(self, query: Any) -> datetime:
        assert str(query) == "SELECT CURRENT_TIMESTAMP"
        return self.now

    async def execute(self, query: Any, *_: object) -> Any:
        if isinstance(query, TextClause):
            statement = str(query)
            assert statement in {
                "SET TRANSACTION READ ONLY",
                "SET LOCAL statement_timeout = '2s'",
            } or statement.startswith(("SELECT kind,status", "SELECT tenant_id,id,"))
            self.statements.append(statement)
            return SimpleNamespace(mappings=lambda: SimpleNamespace(all=lambda: []))
        assert query.is_select
        return self.connection.execute(query)

    def close(self) -> None:
        self.connection.close()
        self.engine.dispose()

    def scope(self, kind: str) -> DispatchScope | None:
        if kind == "sandbox":
            return SandboxDispatchScope(self.tenant)
        if kind == "sandbox_task":
            return SandboxDispatchScope(self.tenant, self.task)
        if kind == "evaluation":
            return EvaluationDispatchScope(self.tenant, self.run)
        return None


@pytest.mark.parametrize("kind", ["default", "sandbox", "sandbox_task", "evaluation"])
@pytest.mark.parametrize("selected_missing", [False, True])
async def test_scoped_native_observation_ignores_only_outside_missing_runs(
    kind: str, selected_missing: bool
) -> None:
    port = ObservationSqlPort()
    try:
        before = port.connection.exec_driver_sql("SELECT * FROM workflow_execution_runs").all()
        reader = SqlExecutionObservationReader(
            cast(AsyncEngine, port), evaluation_scope=port.scope(kind)
        )
        inputs = await reader.read("unit")
        assert len(inputs.runs) == (26 if kind == "default" else 1)
        assert inputs.runs_complete
        assert port.statements[:2] == [
            "SET TRANSACTION READ ONLY",
            "SET LOCAL statement_timeout = '2s'",
        ]
        client = Mock(namespace="unit")

        def handle(workflow_id: str, *, run_id: str) -> Mock:
            selected = next(r for r in inputs.runs if r.workflow_id == workflow_id)
            if selected_missing or (selected.tenant_id, selected.task_id) != (
                port.tenant,
                port.task,
            ):
                return Mock(
                    describe=AsyncMock(
                        side_effect=RPCError("unit missing", RPCStatusCode.NOT_FOUND, b"")
                    )
                )
            native = SimpleNamespace(
                namespace="unit",
                id=workflow_id,
                run_id=run_id,
                workflow_type=TASK_WORKFLOW_NAME,
                task_queue=TASK_WORKFLOW_TASK_QUEUE,
                status=WorkflowExecutionStatus.COMPLETED,
                close_time=port.now,
                memo=AsyncMock(
                    return_value={
                        "gridcrew_tenant_id": str(port.tenant),
                        "gridcrew_task_id": str(port.task),
                    }
                ),
                raw_description=SimpleNamespace(pending_activities=[]),
            )
            return Mock(describe=AsyncMock(return_value=native))

        client.get_workflow_handle.side_effect = handle
        snapshot = await ExecutionObserver(reader, cast(Client, client)).observe()
        known = kind != "default" and not selected_missing
        assert ("native" in snapshot.available) is known
        assert any(p.name == "workflow.runs" for p in snapshot.points) is known
        if kind != "default":
            client.get_workflow_handle.assert_called_once_with(
                inputs.runs[0].workflow_id, run_id=inputs.runs[0].run_id
            )
        assert (
            port.connection.exec_driver_sql("SELECT * FROM workflow_execution_runs").all() == before
        )
    finally:
        port.close()


@pytest.mark.parametrize("kind", ["default", "sandbox", "sandbox_task", "evaluation"])
async def test_native_scope_filter_precedes_bound_and_keeps_default_global_scope(kind: str) -> None:
    port = ObservationSqlPort()
    try:
        inputs = await SqlExecutionObservationReader(
            cast(AsyncEngine, port), evaluation_scope=port.scope(kind)
        ).read("unit", max_runs=1)
        assert len(inputs.runs) == 1
        assert inputs.runs_complete is (kind != "default")
        if kind != "default":
            assert inputs.runs[0].tenant_id == port.tenant and inputs.runs[0].task_id == port.task
    finally:
        port.close()
