"""Real PostgreSQL ordering boundary; Run fixtures are explicitly not CAN evidence."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from gridcrew_application import (
    AuthenticationMethod,
    AuthorizationService,
    AuthorizationSubject,
    OpenWorkflowExecution,
    ResourceConflict,
    TaskService,
    WorkflowCloseReceipt,
)
from gridcrew_domain import ActorType
from gridcrew_persistence import (
    SqlAuthorizationReader,
    SqlSecurityAuditWriter,
    SqlTaskStore,
    SqlTemporalDispatchStore,
)
from gridcrew_persistence.dispatch import _append_execution_event
from gridcrew_persistence.models import (
    AuditEvent,
    ExecutionProjection,
    ExecutionTimelineEvent,
    OutboxEvent,
    TemporalDispatchRecord,
    WorkflowExecutionChain,
    WorkflowExecutionRun,
)
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tests.integration.test_m2_task_delivery import ROOT, _database_urls, _seed_task_source


@pytest.mark.integration
async def test_projection_keeps_same_state_rounds_and_audits_old_or_low_sequence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    migration_url, application_url = _database_urls()
    monkeypatch.setenv("GRIDCREW_DATABASE_URL", migration_url)
    await asyncio.to_thread(command.upgrade, Config(ROOT / "migrations/alembic.ini"), "head")
    migration_engine = create_async_engine(migration_url)
    engine = create_async_engine(application_url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        ids, checksum = await _seed_task_source(migration_engine)
        authorization = AuthorizationService(
            SqlAuthorizationReader.from_engine(engine), SqlSecurityAuditWriter.from_engine(engine)
        )
        subject = AuthorizationSubject(
            principal_id=ids["owner"],
            actor_type=ActorType.HUMAN,
            authentication_method=AuthenticationMethod.BROWSER_SESSION,
            tenant_id=ids["tenant"],
            source_fingerprint="s5-sql-order-fixture",
            correlation_id="s5-sql-order-fixture",
            trace_id="e" * 32,
        )
        task = await TaskService(
            authorization, SqlTaskStore.from_engine(engine), environment="test"
        ).create_task(
            subject,
            business_key=f"s5-sql-order-{uuid4().hex}",
            workspace_id=ids["workspace"],
            employee_release_id=ids["release"],
            goal="SQL projection ordering boundary fixture, not a Temporal execution",
            risk_level="low",
            artifact_id=ids["artifact"],
            artifact_version=1,
            expected_checksum=checksum,
            require_approval=False,
            reason="Verify ordered projection writes only",
            idempotency_key=f"s5-sql-order-{uuid4().hex}",
        )
        old_run, current_run = str(uuid4()), str(uuid4())
        workflow_id = f"s5-sql-order-fixture-{task.id}"
        now = datetime.now(UTC)
        fixture_sessions = async_sessionmaker(migration_engine, expire_on_commit=False)
        async with fixture_sessions() as session, session.begin():
            # This fixture never gets dispatched as a real Temporal Workflow.
            await session.execute(
                update(TemporalDispatchRecord)
                .where(
                    TemporalDispatchRecord.tenant_id == ids["tenant"],
                    TemporalDispatchRecord.target_id == task.id,
                    TemporalDispatchRecord.kind == "start",
                )
                .values(status="rejected", last_error_code="integration_fixture_complete")
            )
            session.add(
                WorkflowExecutionChain(
                    tenant_id=ids["tenant"],
                    task_id=task.id,
                    namespace="default",
                    workflow_id=workflow_id,
                    workflow_type="S5SQLOrderingFixture",
                    task_queue="s5.sql.fixture.never.polled",
                    first_run_id=old_run,
                    current_run_id=current_run,
                    current_generation=2,
                    worker_build_id="s5-sql-order-fixture",
                )
            )
            for generation, run_id in ((1, old_run), (2, current_run)):
                session.add(
                    WorkflowExecutionRun(
                        tenant_id=ids["tenant"],
                        task_id=task.id,
                        run_generation=generation,
                        run_id=run_id,
                        parent_run_id=old_run if generation == 2 else None,
                        worker_build_id="s5-sql-order-fixture",
                        started_at=now,
                    )
                )

        async def append(sequence: int, event_id: str, *, run_id: str = current_run) -> None:
            async with sessions() as session, session.begin():
                await _append_execution_event(
                    session,
                    tenant_id=ids["tenant"],
                    task_id=task.id,
                    namespace="default",
                    workflow_id=workflow_id,
                    run_id=run_id,
                    state="waiting_input",
                    progress=30,
                    source="workflow_activity",
                    source_event_id=event_id,
                    observed_at=now,
                    actor_id=ids["owner"],
                    correlation_id=subject.correlation_id,
                    trace_id=subject.trace_id,
                    detail_code=None,
                    run_sequence=sequence,
                )

        await append(4, f"{task.id}:round4")
        await append(3, f"{task.id}:round3")
        await append(3, f"{task.id}:round3")
        await append(5, f"{task.id}:round5")  # same status is a distinct later fact
        await asyncio.gather(append(7, f"{task.id}:round7"), append(6, f"{task.id}:round6"))
        await append(6, f"{task.id}:late6")
        await append(6, f"{task.id}:late6")
        with pytest.raises(ResourceConflict, match="different contents"):
            await append(2, f"{task.id}:late6")
        await append(999, f"{task.id}:old-run", run_id=old_run)
        await append(999, f"{task.id}:old-run", run_id=old_run)
        store = SqlTemporalDispatchStore.from_engine(engine)
        old_execution = OpenWorkflowExecution(
            tenant_id=ids["tenant"],
            task_id=task.id,
            namespace="default",
            workflow_id=workflow_id,
            run_id=old_run,
        )
        close = WorkflowCloseReceipt(close_status="cancelled", closed_at=now, close_event_id=123)
        await store.record_close(old_execution, close)
        await store.record_close(old_execution, close)
        with pytest.raises(ResourceConflict, match="close receipt changed"):
            await store.record_close(
                old_execution,
                WorkflowCloseReceipt(close_status="completed", closed_at=now, close_event_id=123),
            )
        async with sessions() as session:
            projection = await session.get(ExecutionProjection, (ids["tenant"], task.id))
            assert projection is not None
            assert (projection.run_id, projection.run_generation, projection.run_sequence) == (
                current_run,
                2,
                7,
            )
            assert projection.state == "waiting_input"
            timeline = list(
                (
                    await session.scalars(
                        select(ExecutionTimelineEvent)
                        .where(
                            ExecutionTimelineEvent.tenant_id == ids["tenant"],
                            ExecutionTimelineEvent.task_id == task.id,
                        )
                        .order_by(ExecutionTimelineEvent.chain_sequence)
                    )
                ).all()
            )
            assert [item.run_sequence for item in timeline] in ([4, 5, 7], [4, 5, 6, 7])
            assert [item.chain_sequence for item in timeline] == list(range(1, len(timeline) + 1))
            assert projection.chain_sequence == len(timeline)
            late_events = list(
                (
                    await session.scalars(
                        select(AuditEvent).where(
                            AuditEvent.tenant_id == ids["tenant"],
                            AuditEvent.object_id == task.id,
                            AuditEvent.action == "execution:late_event",
                        )
                    )
                ).all()
            )
            sources = [
                item.after_summary["source_event_id"]
                for item in late_events
                if item.after_summary is not None
            ]
            assert len(sources) == len(set(sources))
            assert {
                f"{task.id}:round3",
                f"{task.id}:late6",
                f"{task.id}:old-run",
                f"temporal:close:{old_run}:123",
            } <= set(sources)
            published = await session.scalar(
                select(func.count())
                .select_from(OutboxEvent)
                .where(
                    OutboxEvent.tenant_id == ids["tenant"],
                    OutboxEvent.aggregate_id == task.id,
                    OutboxEvent.event_type == "gridcrew.execution.projected.v1",
                )
            )
            assert published == len(timeline)  # no outbox for an ignored late event
            old = await session.get(WorkflowExecutionRun, (ids["tenant"], task.id, 1))
            current = await session.get(WorkflowExecutionRun, (ids["tenant"], task.id, 2))
            assert old is not None and old.close_status == "cancelled"
            assert current is not None and current.close_status is None
    finally:
        await engine.dispose()
        await migration_engine.dispose()
