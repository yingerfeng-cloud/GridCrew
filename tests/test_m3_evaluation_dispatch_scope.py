"""Execute actual claim predicates over explicit SQLite selection fixtures.

This tests transport isolation, not PostgreSQL leases, valid evaluation graphs,
authorization or Temporal execution; those remain independent runtime gates.
"""

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4, uuid5

import pytest
from gridcrew_contracts.model_first_business import (
    ACCESS_ID,
    EVALUATION_SOURCES,
    FAILED_FILE_RUN,
    FILE_CHECKPOINT_RETRY,
    FILE_CHECKPOINT_RUN,
    FILE_CHECKPOINT_RUNS,
    FILE_JUDGMENT_PILOT,
    FILE_JUDGMENT_RUN,
    FILE_SCOPE_PILOT,
    FILE_SCOPE_RETEST,
    FILE_SCOPE_RUN,
    FILE_SCORING_RUN,
    KIND,
    PRIMARY,
    PRIMARY_ID,
    REPLACEMENT_FILE_RUN,
    receipt_owner,
    target_basis_id,
)
from gridcrew_persistence.dispatch import SqlTemporalDispatchStore
from gridcrew_persistence.dispatch import _evaluation_candidate_capacity as capacity
from gridcrew_persistence.evaluation_dispatch_scope import EvaluationDispatchScope
from gridcrew_persistence.evaluation_run_models import EvaluationCaseTask
from gridcrew_persistence.evaluation_workflow import SqlEvaluationWorkflowIntents
from gridcrew_persistence.models import TemporalDispatchRecord, WorkflowExecutionChain
from gridcrew_persistence.task_commands import SqlTaskCommandStore
from sqlalchemy import Connection, Select, and_, create_engine, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

INSERT_EVALUATION_MEMBER = (
    "INSERT INTO evaluation_case_tasks (tenant_id,run_id,task_id) VALUES (?,?,?)"
)

EVALUATION_DISPATCH_TABLES = (
    "CREATE TABLE evaluation_case_tasks (tenant_id TEXT,run_id TEXT,task_id TEXT,"
    "round_number INTEGER NOT NULL DEFAULT 1,case_id TEXT NOT NULL DEFAULT 'file_verify-N01',"
    "start_required BOOLEAN NOT NULL DEFAULT TRUE)",
    "CREATE TABLE evidence (id TEXT,tenant_id TEXT,source_kind TEXT,request_id TEXT,"
    "verification_status TEXT)",
)


class DriverUUID(UUID):
    """asyncpg's real UUID is also a stdlib subclass; the SQL gate exercises that driver."""


@pytest.mark.parametrize("driver_tenant,driver_run", [(True, False), (False, True), (True, True)])
def test_native_database_uuid_subclasses_keep_the_same_exact_identity(
    driver_tenant: bool, driver_run: bool
) -> None:
    tenant, run = uuid4(), uuid4()
    actual = EvaluationDispatchScope(
        DriverUUID(str(tenant)) if driver_tenant else tenant,
        DriverUUID(str(run)) if driver_run else run,
    )
    assert actual == EvaluationDispatchScope(tenant, run)


@pytest.mark.parametrize("nil_tenant", [False, True])
def test_database_uuid_subclasses_do_not_make_nil_identities_valid(nil_tenant: bool) -> None:
    with pytest.raises(ValueError, match="non-nil"):
        EvaluationDispatchScope(
            DriverUUID(int=0) if nil_tenant else uuid4(),
            uuid4() if nil_tenant else DriverUUID(int=0),
        )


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

    async def scalar(self, _query: Any) -> UUID:
        # The selection tests isolate predicates, not the independently tested
        # real PostgreSQL per-Run capacity lock or a complete evaluation graph.
        return UUID(int=1)

    async def connection(self, *, execution_options: dict[str, object]) -> None:
        assert execution_options == {"isolation_level": "READ COMMITTED"}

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
                *EVALUATION_DISPATCH_TABLES,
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
            for t, r, task in ((tenant, run, current), (tenant, old_run, previous)):
                c.exec_driver_sql(
                    INSERT_EVALUATION_MEMBER,
                    (t.hex, r.hex, task.hex),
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


@pytest.mark.parametrize("status", ["leased", "outcome_unknown", "acknowledged", "quarantined"])
def test_full_evaluation_run_does_not_starve_other_run_or_ordinary_task(status: str) -> None:
    """Execute production correlated predicates; PG tests separately prove real locks."""
    engine = create_engine("sqlite://")
    tenant, blocked_run, free_run = (uuid4() for _ in range(3))
    occupied, blocked, free, ordinary = [uuid4(), uuid4()], uuid4(), uuid4(), uuid4()
    try:
        with engine.begin() as c:
            _capacity_tables(c)
            # Two occupied starts suffice even if batch_size on each poll was one.
            for task, run, state in (
                (occupied[0], blocked_run, status),
                (occupied[1], blocked_run, status),
                (blocked, blocked_run, "pending"),
                (free, free_run, "pending"),
                (ordinary, None, "pending"),
            ):
                c.exec_driver_sql(
                    "INSERT INTO temporal_dispatch_records VALUES (?,?,'start',?,?)",
                    (task.hex, tenant.hex, task.hex, state),
                )
                if run is not None:
                    c.exec_driver_sql(
                        INSERT_EVALUATION_MEMBER,
                        (tenant.hex, run.hex, task.hex),
                    )
            assert set(c.execute(_pending_capacity()).scalars()) == {free, ordinary}
    finally:
        engine.dispose()


def test_supplement_only_selects_cases_in_the_frozen_pending_set() -> None:
    engine = create_engine("sqlite://")
    tenant, run, retained, pending = (uuid4() for _ in range(4))
    try:
        with engine.begin() as connection:
            _capacity_tables(connection)
            for task in (retained, pending):
                connection.exec_driver_sql(
                    "INSERT INTO temporal_dispatch_records VALUES (?,?,'start',?,'pending')",
                    (task.hex, tenant.hex, task.hex),
                )
                connection.exec_driver_sql(
                    "INSERT INTO evaluation_case_tasks(tenant_id,run_id,task_id,start_required)"
                    " VALUES (?,?,?,?)",
                    (tenant.hex, run.hex, task.hex, task == pending),
                )
            assert set(connection.execute(_pending_capacity()).scalars()) == {pending}
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    "proof_tenant,proof_status,can_continue",
    [("other", "verified", False), ("owner", "unverified", False), ("owner", "verified", True)],
)
@pytest.mark.parametrize("slot", [None, *EVALUATION_SOURCES])
def test_first_business_dispatch_requires_its_tenants_verified_receipt(
    proof_tenant: str, proof_status: str, can_continue: bool, slot: str | None
) -> None:
    engine = create_engine("sqlite://")
    tenant, other, run, unrelated_run = (uuid4() for _ in range(4))
    pilot, next_round, different_case, unrelated = (uuid4() for _ in range(4))
    superseded = slot in {
        "file_evaluation_replacement",
        "file_scoring",
        "file_case_checkpoint",
        "file_case_checkpoint_retry",
        "file_judgment_pilot",
        "file_judgment_run",
        "file_scope_pilot",
        "file_scope_retest",
        "file_scope_run",
    }
    if slot == "file_evaluation_replacement":
        run, unrelated_run = REPLACEMENT_FILE_RUN, FAILED_FILE_RUN
    elif slot == "file_scoring":
        run, unrelated_run = FILE_SCORING_RUN, REPLACEMENT_FILE_RUN
    elif slot == "file_case_checkpoint":
        run, unrelated_run = FILE_CHECKPOINT_RUN, FILE_SCORING_RUN
    elif slot == "file_case_checkpoint_retry":
        run, unrelated_run = FILE_CHECKPOINT_RETRY, FILE_CHECKPOINT_RUN
    elif slot == "file_judgment_pilot":
        run, unrelated_run = FILE_JUDGMENT_PILOT, FILE_CHECKPOINT_RETRY
    elif slot == "file_judgment_run":
        run, unrelated_run = FILE_JUDGMENT_RUN, FILE_JUDGMENT_PILOT
    elif slot == "file_scope_pilot":
        run, unrelated_run = FILE_SCOPE_PILOT, FILE_JUDGMENT_RUN
    elif slot == "file_scope_retest":
        run, unrelated_run = FILE_SCOPE_RETEST, FILE_SCOPE_PILOT
    elif slot == "file_scope_run":
        run, unrelated_run = FILE_SCOPE_RUN, FILE_SCOPE_RETEST
    try:
        with engine.begin() as c:
            _capacity_tables(c)
            for task, member_run, round_number, case in (
                (pilot, run, 1, "file_verify-N02"),
                (next_round, run, 2, "file_verify-N02"),
                (different_case, run, 1, "file_verify-N01"),
                (unrelated, unrelated_run, 1, "file_verify-N01"),
            ):
                c.exec_driver_sql(
                    "INSERT INTO evaluation_case_tasks "
                    "(tenant_id,run_id,task_id,round_number,case_id) VALUES (?,?,?,?,?)",
                    (tenant.hex, member_run.hex, task.hex, round_number, case),
                )
                c.exec_driver_sql(
                    "INSERT INTO temporal_dispatch_records VALUES (?,?,'start',?,'pending')",
                    (task.hex, tenant.hex, task.hex),
                )
            primary_id = target_basis_id(EVALUATION_SOURCES[slot], PRIMARY) if slot else PRIMARY_ID
            access_id = uuid5(receipt_owner(primary_id), "provider-access")
            c.exec_driver_sql(
                "INSERT INTO evidence VALUES (?,?,?,?,'verified')",
                (primary_id.hex, tenant.hex, KIND, run.hex),
            )
            if slot:
                c.exec_driver_sql(
                    "INSERT INTO evidence VALUES (?,?,'model_account_access_v1',NULL,'verified')",
                    (ACCESS_ID.hex, tenant.hex),
                )
            query = _pending_capacity()
            permitted = {pilot} if superseded else {pilot, unrelated}
            assert set(c.execute(query).scalars()) == permitted
            c.exec_driver_sql(
                "INSERT INTO evidence VALUES (?,?,'model_account_access_v1',NULL,?)",
                (access_id.hex, tenant.hex if proof_tenant == "owner" else other.hex, proof_status),
            )
            if can_continue and run not in FILE_CHECKPOINT_RUNS:
                permitted.update((next_round, different_case))
            assert set(c.execute(query).scalars()) == permitted
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    "call_state,attempt_state", [("unknown", "received"), ("received", "unknown")]
)
def test_model_or_attempt_unknown_is_exact_to_its_task_run_and_tenant(
    call_state: str,
    attempt_state: str,
) -> None:
    engine = create_engine("sqlite://")
    tenant, foreign, blocked_run, other_run = (uuid4() for _ in range(4))
    bad, blocked, free, other_tenant_task = (uuid4() for _ in range(4))
    op, call = uuid4(), uuid4()
    try:
        with engine.begin() as c:
            _capacity_tables(c)
            for task, t, run in (
                (bad, tenant, blocked_run),
                (blocked, tenant, blocked_run),
                (free, tenant, other_run),
                (other_tenant_task, foreign, blocked_run),
            ):
                c.exec_driver_sql(
                    INSERT_EVALUATION_MEMBER,
                    (t.hex, run.hex, task.hex),
                )
                c.exec_driver_sql(
                    "INSERT INTO temporal_dispatch_records VALUES (?,?,'start',?,'pending')",
                    (task.hex, t.hex, task.hex),
                )
            c.exec_driver_sql(
                "INSERT INTO activity_operations VALUES (?,?,?,'model_call')",
                (tenant.hex, op.hex, bad.hex),
            )
            c.exec_driver_sql(
                "INSERT INTO model_calls VALUES (?,?,?,?)",
                (tenant.hex, call.hex, op.hex, call_state),
            )
            c.exec_driver_sql(
                "INSERT INTO model_call_attempts (tenant_id,call_id,state) VALUES (?,?,?)",
                (tenant.hex, call.hex, attempt_state),
            )
            assert set(c.execute(_pending_capacity()).scalars()) == {free, other_tenant_task}
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    "category,reason,outcome,receipt_attempt,foreign_receipt,blocked",
    [
        ("permanent_dependency", "wire.http_response_error", "failed", 1, False, True),
        ("transient_dependency", "wire.http_response_error", "failed", 1, False, False),
        ("validation", "model.semantic_validation_required", "failed", 1, False, False),
        ("validation", "wire.http_response_error", "failed", 1, False, False),
        ("permanent_dependency", "model.actual_model_mismatch", "failed", 1, False, False),
        ("permanent_dependency", "wire.http_response_error", "succeeded", 1, False, False),
        ("permanent_dependency", "wire.http_response_error", "failed", 2, False, False),
        ("permanent_dependency", "wire.http_response_error", "failed", 1, True, False),
    ],
)
def test_permanent_http_failure_stops_only_its_run_and_preserves_other_work(
    category: str,
    reason: str,
    outcome: str,
    receipt_attempt: int,
    foreign_receipt: bool,
    blocked: bool,
) -> None:
    """Execute the production selection, including JSON receipt and exact attempt joins."""
    engine = create_engine("sqlite://")
    tenant, foreign, run, other_run = (uuid4() for _ in range(4))
    bad, pending, free, ordinary, other_tenant = (uuid4() for _ in range(5))
    operation, call = uuid4(), uuid4()
    try:
        with engine.begin() as c:
            _capacity_tables(c)
            for task, t, assigned_run in (
                (bad, tenant, run),
                (pending, tenant, run),
                (free, tenant, other_run),
                (ordinary, tenant, None),
                (other_tenant, foreign, run),
            ):
                c.exec_driver_sql(
                    "INSERT INTO temporal_dispatch_records VALUES (?,?,'start',?,'pending')",
                    (task.hex, t.hex, task.hex),
                )
                if assigned_run is not None:
                    c.exec_driver_sql(
                        INSERT_EVALUATION_MEMBER,
                        (t.hex, assigned_run.hex, task.hex),
                    )
            c.exec_driver_sql(
                "INSERT INTO activity_operations VALUES (?,?,?,'model_call')",
                (tenant.hex, operation.hex, bad.hex),
            )
            c.exec_driver_sql(
                "INSERT INTO model_calls VALUES (?,?,?,'received')",
                (tenant.hex, call.hex, operation.hex),
            )
            c.exec_driver_sql(
                "INSERT INTO model_call_attempts VALUES (?,?,'received',1)",
                (tenant.hex, call.hex),
            )
            c.exec_driver_sql(
                "INSERT INTO model_call_receipts VALUES (?,?,?,?)",
                (
                    foreign.hex if foreign_receipt else tenant.hex,
                    call.hex,
                    receipt_attempt,
                    json.dumps(
                        {"outcome": outcome, "error": {"category": category, "reason_code": reason}}
                    ),
                ),
            )
            expected = {free, ordinary, other_tenant}
            if not blocked:
                expected.update((bad, pending))
            assert set(c.execute(_pending_capacity()).scalars()) == expected
            assert c.exec_driver_sql("SELECT COUNT(*) FROM model_call_receipts").scalar() == 1
    finally:
        engine.dispose()


def _pending_capacity() -> Select[tuple[UUID]]:
    return (
        select(TemporalDispatchRecord.id)
        .outerjoin(
            EvaluationCaseTask,
            and_(
                EvaluationCaseTask.tenant_id == TemporalDispatchRecord.tenant_id,
                EvaluationCaseTask.task_id == TemporalDispatchRecord.target_id,
            ),
        )
        .where(TemporalDispatchRecord.status == "pending", capacity())
    )


def _capacity_tables(c: Connection) -> None:
    for ddl in (
        "CREATE TABLE temporal_dispatch_records (id TEXT,tenant_id TEXT,kind TEXT,"
        "target_id TEXT,status TEXT)",
        *EVALUATION_DISPATCH_TABLES,
        "CREATE TABLE workflow_execution_chains (tenant_id TEXT,task_id TEXT,namespace TEXT,"
        "workflow_id TEXT,current_run_id TEXT,current_generation INTEGER)",
        "CREATE TABLE workflow_execution_runs (tenant_id TEXT,task_id TEXT,run_id TEXT,"
        "run_generation INTEGER,close_status TEXT,closed_at TEXT)",
        "CREATE TABLE execution_projections (tenant_id TEXT,task_id TEXT,namespace TEXT,"
        "workflow_id TEXT,run_id TEXT,run_generation INTEGER,source TEXT,"
        "sync_status TEXT,state TEXT)",
        "CREATE TABLE activity_operations (tenant_id TEXT,operation_id TEXT,"
        "task_id TEXT,operation_type TEXT)",
        "CREATE TABLE model_calls (tenant_id TEXT,id TEXT,operation_id TEXT,state TEXT)",
        "CREATE TABLE model_call_attempts (tenant_id TEXT,call_id TEXT,state TEXT,"
        "number INTEGER DEFAULT 1)",
        "CREATE TABLE model_call_receipts (tenant_id TEXT,call_id TEXT,"
        "attempt_number INTEGER,body TEXT)",
    ):
        c.exec_driver_sql(ddl)
