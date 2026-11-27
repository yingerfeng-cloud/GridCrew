"""Actual PG claim/lock statements; metadata clones are not full180/native/IAM proof.

The owned schema copies migrated columns/checks, deliberately not FK/graph triggers.
It isolates the transport reservation algorithm and real default/scoped concurrency;
existing evaluation creation/graph gates separately prove the complete180 authority.
No Workflow, model, tool, source service or human action is executed by these tests.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from gridcrew_application import StartDispatch
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.dispatch import SqlTemporalDispatchStore
from gridcrew_persistence.evaluation_dispatch_scope import EvaluationDispatchScope
from gridcrew_persistence.evaluation_run_models import EvaluationCaseTask, EvaluationRun
from gridcrew_persistence.model_call_models import ModelCall, ModelCallAttempt
from gridcrew_persistence.models import (
    ActivityOperation,
    Task,
    TaskInputArtifact,
    TemporalDispatchRecord,
)
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.sql.elements import ColumnElement, SQLColumnExpression

from tests.integration.test_m2_task_delivery import _seed_task_source
from tests.integration.test_m3_registry_migrations import (
    M3_HEAD,
    migrate,
    owned_runtime_url,
    owned_url,
)

pytestmark = pytest.mark.integration
TABLES = (
    "evaluation_runs",
    "evaluation_case_tasks",
    "tasks",
    "task_input_artifacts",
    "temporal_dispatch_records",
    "principals",
    "employee_releases",
    "workflow_execution_chains",
    "workflow_execution_runs",
    "execution_projections",
    "activity_operations",
    "model_calls",
    "model_call_attempts",
    "model_call_receipts",
)


@dataclass
class Fixture:
    engine: AsyncEngine
    ids: dict[str, UUID]
    now: datetime

    def store(self, run: UUID | None) -> SqlTemporalDispatchStore:
        return SqlTemporalDispatchStore.from_engine(
            self.engine,
            evaluation_scope=EvaluationDispatchScope(self.ids["tenant"], run) if run else None,
        )

    async def claim(self, run: UUID | None, batch: int = 20) -> tuple[StartDispatch, ...]:
        return await self.store(run).claim_starts(
            worker_id="PG-metadata-query-" + uuid4().hex,
            now=self.now,
            lease_duration=timedelta(seconds=30),
            batch_size=batch,
        )


@asynccontextmanager
async def fixture(*, extra_tables: tuple[str, ...] = ()) -> AsyncIterator[Fixture]:
    migration = owned_url()
    await asyncio.to_thread(migrate, migration, M3_HEAD)
    seed = create_async_engine(migration)
    schema = "m3_dispatch_query_" + uuid4().hex
    runtime = None
    try:
        ids, _ = await _seed_task_source(seed)
        async with seed.begin() as c:
            await c.execute(text(f'CREATE SCHEMA "{schema}"'))
            for table in (*TABLES, *extra_tables):
                await c.execute(
                    text(
                        f'CREATE TABLE "{schema}"."{table}" '
                        f'(LIKE public."{table}" INCLUDING DEFAULTS INCLUDING CONSTRAINTS)'
                    )
                )
            for table in ("principals", "employee_releases"):
                await c.execute(
                    text(
                        f'INSERT INTO "{schema}"."{table}" SELECT * FROM public."{table}"'  # noqa: S608 -- fixed table tuple, generated owned schema
                    )
                )
            await c.execute(text(f'GRANT USAGE ON SCHEMA "{schema}" TO gridcrew'))
            await c.execute(
                text(f'GRANT SELECT,INSERT,UPDATE ON ALL TABLES IN SCHEMA "{schema}" TO gridcrew')
            )
        runtime = create_async_engine(
            owned_runtime_url(),
            connect_args={"server_settings": {"search_path": f'"{schema}",public'}},
        )
        yield Fixture(runtime, ids, datetime.now(UTC))
    finally:
        if runtime is not None:
            await runtime.dispose()
        async with seed.begin() as c:
            await c.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        await seed.dispose()


async def assigned(f: Fixture, *, count: int = 5) -> tuple[UUID, list[UUID]]:
    run, checksum = uuid4(), payload_checksum({"query_fixture": uuid4().hex})
    tasks = []
    async with async_sessionmaker(f.engine, expire_on_commit=False)() as s, s.begin():
        s.add(
            EvaluationRun(
                id=run,
                tenant_id=f.ids["tenant"],
                organization_id=f.ids["organization"],
                workspace_id=f.ids["workspace"],
                employee_id=f.ids["employee"],
                release_id=f.ids["release"],
                evaluation_context_id=uuid4(),
                suite_id=uuid4(),
                suite_version=1,
                dataset_id=uuid4(),
                dataset_version=1,
                requested_by=f.ids["owner"],
                request_key=uuid4().hex,
                request_hash=checksum,
                snapshot={"query_fixture_not_complete180": True},
                checksum=checksum,
                created_at=f.now,
            )
        )
        for index in range(count):
            task, command = uuid4(), uuid4()
            tasks.append(task)
            s.add(
                Task(
                    id=task,
                    tenant_id=f.ids["tenant"],
                    business_key=uuid4().hex,
                    organization_id=f.ids["organization"],
                    workspace_id=f.ids["workspace"],
                    requester_principal_id=f.ids["owner"],
                    owner_principal_id=f.ids["owner"],
                    employee_release_id=f.ids["release"],
                    goal="PG statement-only fixture",
                    risk_level="low",
                    input_manifest={},
                    input_digest=checksum,
                    version=1,
                )
            )
            s.add(
                EvaluationCaseTask(
                    tenant_id=f.ids["tenant"],
                    run_id=run,
                    round_number=1,
                    case_id=f"file_verify-N{index + 1:02}",
                    task_id=task,
                    input_digest=checksum,
                )
            )
            s.add(
                TaskInputArtifact(
                    tenant_id=f.ids["tenant"],
                    task_id=task,
                    artifact_id=f.ids["artifact"],
                    artifact_version=1,
                    input_role="primary",
                )
            )
            body = {
                "workflow_id": "query-only-" + task.hex,
                "workflow_type": "DigitalEmployeeTaskWorkflow",
                "workflow_build_id": "gridcrew-m2-file-verifier-v1",
                "task_queue": "query-only",
                "correlation_id": "query-only",
                "trace_id": "query-only",
            }
            s.add(
                TemporalDispatchRecord(
                    id=uuid4(),
                    tenant_id=f.ids["tenant"],
                    kind="start",
                    target_id=task,
                    command_id=command,
                    payload=body,
                    payload_hash=payload_checksum(body),
                    actor_id=f.ids["owner"],
                    expires_at=f.now + timedelta(hours=12),
                    status="pending",
                    attempt_count=0,
                    available_at=f.now,
                    created_at=f.now,
                )
            )
    return run, tasks


async def state(f: Fixture, task: UUID, status: str) -> None:
    async with f.engine.begin() as c:
        await c.execute(
            update(TemporalDispatchRecord)
            .where(TemporalDispatchRecord.target_id == task)
            .values(
                status=status,
                lease_owner="old-query-owner" if status == "leased" else None,
                lease_expires_at=f.now - timedelta(seconds=1) if status == "leased" else None,
            )
        )


async def terminal(f: Fixture, task: UUID, *, stale: bool = False, closed: bool = True) -> None:
    """Metadata port only: production record_close/native authorization tested separately."""
    values = {
        "tenant": f.ids["tenant"],
        "task": task,
        "native": str(uuid4()),
        "now": f.now,
        "closed": f.now if closed else None,
        "generation": 2 if stale else 1,
    }
    async with f.engine.begin() as c:
        await c.execute(
            text(
                "INSERT INTO workflow_execution_chains "
                "(tenant_id,task_id,namespace,workflow_id,workflow_type,task_queue,first_run_id,"
                "current_run_id,current_generation,worker_build_id) VALUES "
                "(:tenant,:task,'query-only',:native,'DigitalEmployeeTaskWorkflow','query-only',"
                ":native,:native,1,'query-only')"
            ),
            values,
        )
        await c.execute(
            text(
                "INSERT INTO workflow_execution_runs "
                "(tenant_id,task_id,run_generation,run_id,worker_build_id,"
                "started_at,closed_at,close_status) "
                "VALUES (:tenant,:task,1,:native,'query-only',:now,:closed,'failed')"
            ),
            values,
        )
        await c.execute(
            text(
                "INSERT INTO execution_projections "
                "(tenant_id,task_id,state,namespace,workflow_id,run_id,run_generation,run_sequence,"
                "chain_sequence,progress,source,source_event_id,observed_at,"
                "synchronized_at,sync_status) VALUES "
                "(:tenant,:task,'failed','query-only',:native,:native,:generation,1,1,100,"
                "'temporal_history',:native,:now,:now,'current')"
            ),
            values,
        )


async def unknown(f: Fixture, task: UUID, *, attempt_only: bool) -> None:
    async with async_sessionmaker(f.engine)() as s, s.begin():
        call, op = uuid4(), uuid4()
        s.add(
            ActivityOperation(
                tenant_id=f.ids["tenant"],
                operation_id=op,
                task_id=task,
                operation_type="model_call",
                target_type="query-only",
                target_id=uuid4(),
                request_hash="a" * 64,
                state="claimed",
                first_run_id=str(uuid4()),
                attempt_count=1,
            )
        )
        s.add(
            ModelCall(
                id=call,
                tenant_id=f.ids["tenant"],
                operation_id=op,
                call_key=uuid4().hex,
                model_policy_id=uuid4(),
                model_policy_version=1,
                request_hash="a" * 64,
                request_body={},
                budget_reservation_id=uuid4(),
                deadline=f.now + timedelta(seconds=90),
                state="received" if attempt_only else "unknown",
                fence=1,
                attempt_count=1,
            )
        )
        if attempt_only:
            s.add(
                ModelCallAttempt(
                    tenant_id=f.ids["tenant"],
                    call_id=call,
                    number=1,
                    fence=1,
                    claim_handle=uuid4(),
                    owner_principal_id=f.ids["owner"],
                    lease_until=f.now + timedelta(seconds=60),
                    target_key="query-only",
                    state="unknown",
                )
            )


async def test_default_and_scoped_concurrent_claims_never_reserve_more_than_two() -> None:
    async with fixture() as f:
        run, _ = await assigned(f)
        first, second = await asyncio.wait_for(asyncio.gather(f.claim(None), f.claim(run)), 10)
        assert len(first) + len(second) <= 2
        # SKIP LOCKED intentionally permits a zero-work race; one fresh poll fills it.
        await f.claim(None)
        async with f.engine.connect() as c:
            assert (
                await c.scalar(
                    select(func.count())
                    .select_from(TemporalDispatchRecord)
                    .where(TemporalDispatchRecord.status == "leased")
                )
                == 2
            )
        assert await f.claim(run, batch=1) == ()


async def test_pending_selection_cannot_hide_an_occupied_slot_in_the_same_run() -> None:
    async with fixture() as f:
        run, tasks = await assigned(f)
        await state(f, tasks[0], "acknowledged")

        class PendingSubset(EvaluationDispatchScope):
            def tasks(
                self, tenant: SQLColumnExpression[UUID], task: SQLColumnExpression[UUID]
            ) -> ColumnElement[bool]:
                return super().tasks(tenant, task) & task.in_(tasks[1:])

        store = SqlTemporalDispatchStore.from_engine(
            f.engine, evaluation_scope=PendingSubset(f.ids["tenant"], run)
        )
        claimed = await store.claim_starts(
            worker_id="pending-subset",
            now=f.now,
            lease_duration=timedelta(seconds=30),
            batch_size=2,
        )
        assert len(claimed) == 1 and claimed[0].task_id in tasks[1:]
        assert await f.claim(run) == ()


@pytest.mark.parametrize("scoped", [False, True])
@pytest.mark.parametrize("stale,closed", [(False, False), (True, True), (False, True)])
async def test_only_current_trusted_native_terminal_projection_releases_a_slot(
    scoped: bool, stale: bool, closed: bool
) -> None:
    async with fixture() as f:
        run, tasks = await assigned(f)
        for task in tasks[:2]:
            await state(f, task, "acknowledged")
        await terminal(f, tasks[0], stale=stale, closed=closed)
        assert len(await f.claim(run if scoped else None)) == (1 if closed and not stale else 0)


@pytest.mark.parametrize("attempt_only", [False, True])
async def test_unknown_stops_only_its_run_in_default_and_selected_paths(attempt_only: bool) -> None:
    async with fixture() as f:
        blocked, tasks = await assigned(f)
        other, _ = await assigned(f)
        await unknown(f, tasks[0], attempt_only=attempt_only)
        assert await f.claim(blocked) == ()
        available = await f.claim(None, batch=1)
        assert len(available) == 1
        async with f.engine.connect() as c:
            assert (
                await c.scalar(
                    select(EvaluationCaseTask.run_id).where(
                        EvaluationCaseTask.task_id == available[0].task_id
                    )
                )
                == other
            )


async def test_expired_lease_and_unknown_start_keep_their_slots_and_original_identity() -> None:
    async with fixture() as f:
        run, tasks = await assigned(f)
        await state(f, tasks[0], "leased")
        await state(f, tasks[1], "outcome_unknown")
        claims = await f.claim(None)
        assert {row.task_id for row in claims} == set(tasks[:2])
        assert await f.claim(run) == ()
