"""Execute sandbox selection SQL offline; this is not runtime/IAM/PG acceptance."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application.dispatch import EVALUATION_DISPATCH_POLICY
from gridcrew_persistence.dispatch import SqlTemporalDispatchStore
from gridcrew_persistence.evaluation_workflow import SqlEvaluationWorkflowIntents
from gridcrew_persistence.models import TemporalDispatchRecord, WorkflowExecutionChain
from gridcrew_persistence.sandbox_dispatch_scope import SandboxDispatchScope
from gridcrew_persistence.task_commands import SqlTaskCommandStore
from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.test_m3_evaluation_dispatch_scope import Capture, DriverUUID, _capacity_tables


@pytest.mark.parametrize("task", [None, uuid4()])
def test_sandbox_scope_accepts_real_driver_uuid_and_keeps_fixed_bound(task: UUID | None) -> None:
    tenant = uuid4()
    scope = SandboxDispatchScope(DriverUUID(str(tenant)), task)
    assert scope == SandboxDispatchScope(tenant, task)
    assert scope.maximum_in_flight == EVALUATION_DISPATCH_POLICY.maximum_in_flight == 2
    assert not hasattr(scope, "run_id")


@pytest.mark.parametrize(
    "tenant,task",
    [(UUID(int=0), None), (uuid4(), UUID(int=0)), ("bad", None), (uuid4(), "bad")],
)
def test_sandbox_scope_rejects_nil_or_untyped_identities(tenant: Any, task: Any) -> None:
    with pytest.raises(ValueError, match="non-nil"):
        SandboxDispatchScope(tenant, task)


@pytest.mark.parametrize("selection", ["start", "command", "root", "close"])
@pytest.mark.parametrize("scope_kind", ["all", "exact", "missing", "evaluation", "foreign"])
async def test_real_transport_predicates_only_select_persisted_sandbox_tasks(
    selection: str, scope_kind: str
) -> None:
    tenant, other_tenant = uuid4(), uuid4()
    first, second, evaluation, ordinary, foreign = (uuid4() for _ in range(5))
    selected_task = {
        "all": None,
        "exact": first,
        "missing": uuid4(),
        "evaluation": evaluation,
        "foreign": foreign,
    }[scope_kind]
    scope = SandboxDispatchScope(tenant, selected_task)
    capture = Capture()
    sessions = cast(async_sessionmaker[AsyncSession], capture)
    now = datetime.now(UTC)
    result: tuple[object, ...]
    if selection == "start":
        result = await SqlTemporalDispatchStore(sessions, evaluation_scope=scope).claim_starts(
            worker_id="sandbox-software",
            now=now,
            lease_duration=timedelta(seconds=30),
            batch_size=20,
        )
    elif selection == "command":
        result = await SqlTaskCommandStore(sessions, evaluation_scope=scope).claim_updates(
            worker_id="sandbox-software",
            now=now,
            lease_duration=timedelta(seconds=30),
            batch_size=20,
        )
    elif selection == "root":
        result = await SqlEvaluationWorkflowIntents(sessions, evaluation_scope=scope).claim(
            "sandbox-software", now, timedelta(seconds=30), 20
        )
    else:
        result = await SqlTemporalDispatchStore(sessions, evaluation_scope=scope).open_executions(
            limit=20
        )
    assert result == ()
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as c:
            for ddl in (
                "CREATE TABLE sandbox_task_bindings (tenant_id TEXT, task_id TEXT)",
                "CREATE TABLE evaluation_case_tasks (tenant_id TEXT, run_id TEXT, task_id TEXT)",
                "CREATE TABLE task_commands (tenant_id TEXT, task_id TEXT, command_id TEXT)",
                "CREATE TABLE temporal_dispatch_records (id TEXT,tenant_id TEXT,kind TEXT,"
                "target_id TEXT,command_id TEXT,status TEXT,available_at TEXT,created_at TEXT,"
                "lease_expires_at TEXT)",
                "CREATE TABLE workflow_execution_chains (tenant_id TEXT,task_id TEXT,"
                "current_generation INTEGER,workflow_type TEXT,current_run_id TEXT,"
                "namespace TEXT,workflow_id TEXT)",
                "CREATE TABLE workflow_execution_runs (tenant_id TEXT,task_id TEXT,"
                "run_generation INTEGER,close_status TEXT,last_reconcile_attempt_at TEXT,"
                "started_at TEXT,run_id TEXT,closed_at TEXT)",
                "CREATE TABLE execution_projections (tenant_id TEXT,task_id TEXT,namespace TEXT,"
                "workflow_id TEXT,run_id TEXT,run_generation INTEGER,source TEXT,"
                "sync_status TEXT,state TEXT)",
                "CREATE TABLE model_calls (tenant_id TEXT,id TEXT,operation_id TEXT,state TEXT)",
                "CREATE TABLE model_call_attempts (tenant_id TEXT,call_id TEXT,state TEXT,"
                "number INTEGER DEFAULT 1)",
                "CREATE TABLE model_call_receipts (tenant_id TEXT,call_id TEXT,"
                "attempt_number INTEGER,body TEXT)",
                "CREATE TABLE activity_operations (tenant_id TEXT,operation_id TEXT,"
                "task_id TEXT,operation_type TEXT)",
            ):
                c.exec_driver_sql(ddl)
            for t, task in ((tenant, first), (tenant, second), (other_tenant, foreign)):
                c.exec_driver_sql(
                    "INSERT INTO sandbox_task_bindings VALUES (?,?)", (t.hex, task.hex)
                )
            c.exec_driver_sql(
                "INSERT INTO evaluation_case_tasks VALUES (?,?,?)",
                (tenant.hex, uuid4().hex, evaluation.hex),
            )
            for t, task in (
                (tenant, first),
                (tenant, second),
                (tenant, evaluation),
                (tenant, ordinary),
                (other_tenant, foreign),
                # A foreign dispatch with the same Task ID must still be excluded.
                (other_tenant, first),
            ):
                command = uuid4()
                c.exec_driver_sql(
                    "INSERT INTO task_commands VALUES (?,?,?)", (t.hex, task.hex, command.hex)
                )
                target = uuid4() if selection in {"command", "root"} else task
                kind = {"command": "update", "root": "evaluation"}.get(selection, "start")
                c.exec_driver_sql(
                    "INSERT INTO temporal_dispatch_records VALUES (?,?,?,?,?,'pending',?,?,NULL)",
                    (task.hex, t.hex, kind, target.hex, command.hex, "2000-01-01", "2000-01-01"),
                )
                c.exec_driver_sql(
                    "INSERT INTO workflow_execution_chains "
                    "(tenant_id,task_id,current_generation,workflow_type) "
                    "VALUES (?,?,1,'DigitalEmployeeTaskWorkflow')",
                    (t.hex, task.hex),
                )
                c.exec_driver_sql(
                    "INSERT INTO workflow_execution_runs "
                    "(tenant_id,task_id,run_generation,close_status,"
                    "last_reconcile_attempt_at,started_at) VALUES (?,?,1,NULL,NULL,?)",
                    (t.hex, task.hex, "2000-01-01"),
                )
            before = c.exec_driver_sql("SELECT * FROM temporal_dispatch_records ORDER BY id").all()
            column = (
                WorkflowExecutionChain.task_id
                if selection == "close"
                else TemporalDispatchRecord.id
            )
            actual = c.execute(capture.query.with_only_columns(column)).scalars().all()
            expected = [] if scope_kind not in {"all", "exact"} or selection == "root" else [first]
            if scope_kind == "all" and selection != "root":
                expected.append(second)
            assert sorted(actual) == sorted(expected)
            assert (
                c.exec_driver_sql("SELECT * FROM temporal_dispatch_records ORDER BY id").all()
                == before
            )
    finally:
        engine.dispose()


@pytest.mark.parametrize("single_task", [False, True])
async def test_sandbox_selectors_share_tenant_lock_and_fixed_in_flight_limit(
    single_task: bool,
) -> None:
    tenant, first, second, pending = (uuid4() for _ in range(4))

    class FullCapture(Capture):
        reads = 0
        locked: Any
        occupied: Any
        candidates: Any

        async def scalar(self, query: Any) -> UUID:
            # Nothing can resolve/claim a new Task while both slots are reserved.
            assert self.reads == 0
            self.locked = query
            return tenant

        async def scalars(self, query: Any) -> Any:
            self.reads += 1
            if self.reads == 1:
                self.occupied = query
                return SimpleNamespace(all=lambda: [first, second])
            assert self.reads == 2
            self.candidates = query
            return SimpleNamespace(all=lambda: [SimpleNamespace(target_id=pending)])

    capture = FullCapture()
    scope = SandboxDispatchScope(tenant, pending if single_task else None)
    result = await SqlTemporalDispatchStore(
        cast(async_sessionmaker[AsyncSession], capture), evaluation_scope=scope
    ).claim_starts(
        worker_id="sandbox-software",
        now=datetime.now(UTC),
        lease_duration=timedelta(seconds=30),
        batch_size=20,
    )
    assert result == ()
    assert capture.reads == 2
    assert "tenants" in str(capture.locked) and "FOR UPDATE" in str(capture.locked)
    # Exact-task selection still counts all tenant sandbox reservations.
    params = capture.occupied.compile().params
    assert tenant in params.values()
    assert pending not in params.values()
    assert "sandbox_task_bindings" in str(capture.occupied)
    assert any(
        isinstance(value, list) and set(value) == {first, second}
        for value in capture.candidates.compile().params.values()
    )
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as c:
            _capacity_tables(c)
            c.exec_driver_sql("CREATE TABLE sandbox_task_bindings (tenant_id TEXT, task_id TEXT)")
            for name in ("available_at", "created_at", "lease_expires_at"):
                c.exec_driver_sql(f"ALTER TABLE temporal_dispatch_records ADD {name} TEXT")
            # More pending Tasks than batch_size must not hide occupied retries.
            queued = [pending, *(uuid4() for _ in range(24))]
            for task in [*queued, first, second]:
                c.exec_driver_sql(
                    "INSERT INTO sandbox_task_bindings VALUES (?,?)", (tenant.hex, task.hex)
                )
                c.exec_driver_sql(
                    "INSERT INTO temporal_dispatch_records "
                    "(id,tenant_id,kind,target_id,status,available_at,created_at,lease_expires_at) "
                    "VALUES (?,?,'start',?,?,?,?,?)",
                    (
                        task.hex,
                        tenant.hex,
                        task.hex,
                        "outcome_unknown"
                        if task == first
                        else "leased"
                        if task == second
                        else "pending",
                        "2000-01-01",
                        "2000-01-01" if task in queued else "2001-01-01",
                        "2000-01-01",
                    ),
                )
            assert set(c.execute(capture.occupied).scalars()) == {first, second}
            assert set(
                c.execute(
                    capture.candidates.with_only_columns(TemporalDispatchRecord.target_id)
                ).scalars()
            ) == (set() if single_task else {first, second})
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    "options",
    [
        ["--sandbox-only", "--sandbox-task-id", str(uuid4())],
        ["--sandbox-only", "--evaluation-run-id", str(uuid4())],
        ["--sandbox-task-id", str(uuid4()), "--evaluation-run-id", str(uuid4())],
    ],
)
def test_cli_scope_flags_are_mutually_exclusive_before_loading_runtime(
    options: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import Mock

    from scripts import run_m3_reference_dispatcher as entry

    load = Mock(side_effect=AssertionError("invalid selection cannot load runtime"))
    monkeypatch.setattr(entry, "load", load)
    with pytest.raises(SystemExit) as rejected:
        entry.main(["--plan", "unused.json", *options])
    assert rejected.value.code == 2
    load.assert_not_called()


@pytest.mark.parametrize("single_task", [False, True])
def test_sandbox_cli_review_is_offline_and_does_not_fabricate_evaluation_run(
    single_task: bool,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import json
    from unittest.mock import AsyncMock, Mock

    from scripts import run_m3_reference_dispatcher as entry

    tenant, task = uuid4(), uuid4()
    pack = SimpleNamespace(
        checksum="a" * 64, plan={"tenant_id": str(tenant), "project": "sandbox-review"}
    )
    monkeypatch.setattr(entry, "load", lambda _: pack)
    start = AsyncMock(side_effect=AssertionError("offline review cannot start transport"))
    telemetry = Mock(side_effect=AssertionError("offline review cannot open telemetry"))
    monkeypatch.setattr(entry, "run_dispatcher", start)
    monkeypatch.setattr(entry, "local_otlp", telemetry)
    option = ["--sandbox-task-id", str(task)] if single_task else ["--sandbox-only"]
    assert entry.main(["--plan", "unused.json", *option]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["sandbox_only"] is True
    assert result["sandbox_task_id"] == (str(task) if single_task else None)
    assert result["evaluation_run_id"] is None
    assert result["starts_or_model_calls"] == 0
    start.assert_not_called()
    telemetry.assert_not_called()


async def test_sandbox_dispatcher_keeps_polling_when_ui_has_not_created_a_task_yet(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    from unittest.mock import AsyncMock, Mock

    from gridcrew_dispatcher import main as dispatcher
    from sqlalchemy.ext.asyncio import AsyncEngine
    from temporalio.client import Client

    from scripts.generate_openapi import generated_settings

    stopped = asyncio.Event()
    scope = SandboxDispatchScope(uuid4())
    empty = SimpleNamespace(claimed=0, acknowledged=0, retried=0, outcome_unknown=0, rejected=0)
    polls = 0

    async def poll(_worker: str) -> SimpleNamespace:
        nonlocal polls
        polls += 1
        if polls == 3:
            stopped.set()
            return SimpleNamespace(
                claimed=1, acknowledged=1, retried=0, outcome_unknown=0, rejected=0
            )
        return empty

    task_service = SimpleNamespace(run_once=poll, reconcile_closed=AsyncMock(return_value=0))
    auxiliary = SimpleNamespace(run_once=AsyncMock(return_value=empty))
    unrelated = SimpleNamespace(
        run_once=AsyncMock(side_effect=AssertionError("sandbox cannot claim unrelated work"))
    )
    monkeypatch.setattr(dispatcher, "TemporalDispatchService", lambda *a, **k: task_service)
    monkeypatch.setattr(dispatcher, "TemporalCommandDispatchService", lambda *a, **k: auxiliary)
    monkeypatch.setattr(dispatcher, "EvaluationWorkflowDispatchService", lambda *a, **k: auxiliary)
    for name in (
        "EmployeePublicationDispatchService",
        "ScheduleCreateDispatchService",
        "ScheduleStateDispatchService",
    ):
        monkeypatch.setattr(dispatcher, name, lambda *a, **k: unrelated)
    monkeypatch.setattr(
        Client, "connect", AsyncMock(return_value=SimpleNamespace(namespace="offline"))
    )

    async def observe(*_args: object, **_kwargs: object) -> None:
        await stopped.wait()

    monkeypatch.setattr(dispatcher, "observe_execution", observe)
    log = Mock()
    monkeypatch.setattr(dispatcher, "logger", log)
    settings = generated_settings().model_copy(
        update={"event_publisher_poll_interval_seconds": 0.001}
    )
    await asyncio.wait_for(
        dispatcher._run_dispatcher(
            settings,
            cast(AsyncEngine, None),
            Mock(),
            stop=stopped,
            reference_inputs=True,
            evaluation_scope=scope,
        ),
        timeout=2,
    )
    assert polls == 3
    unrelated.run_once.assert_not_awaited()
    metadata = log.info.call_args_list[0].kwargs["extra"]
    assert metadata["sandbox_only"] is True
    assert metadata["evaluation_run_id"] is None
