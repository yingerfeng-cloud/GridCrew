"""S5 close reconciliation must not starve fresh runs behind old unknown runs."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from gridcrew_application import (
    AuthenticationMethod,
    AuthorizationService,
    AuthorizationSubject,
    TaskService,
)
from gridcrew_domain import ActorType
from gridcrew_persistence import (
    SqlAuthorizationReader,
    SqlSecurityAuditWriter,
    SqlTaskStore,
    SqlTemporalDispatchStore,
)
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from tests.integration.test_m2_task_delivery import ROOT, _database_urls, _seed_task_source


@pytest.mark.integration
async def test_open_execution_claim_rotates_past_old_unknown_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    migration_url, application_url = _database_urls()
    monkeypatch.setenv("GRIDCREW_DATABASE_URL", migration_url)
    await asyncio.to_thread(command.upgrade, Config(ROOT / "migrations/alembic.ini"), "head")
    migration_engine = create_async_engine(migration_url)
    application_engine = create_async_engine(application_url)
    try:
        ids, checksum = await _seed_task_source(migration_engine)
        authorization = AuthorizationService(
            SqlAuthorizationReader.from_engine(application_engine),
            SqlSecurityAuditWriter.from_engine(application_engine),
        )
        service = TaskService(
            authorization,
            SqlTaskStore.from_engine(application_engine),
            environment="test",
        )
        subject = AuthorizationSubject(
            principal_id=ids["owner"],
            actor_type=ActorType.HUMAN,
            authentication_method=AuthenticationMethod.BROWSER_SESSION,
            tenant_id=ids["tenant"],
            source_fingerprint="s5-reconcile-fairness",
            correlation_id="s5-reconcile-fairness",
            trace_id="a" * 32,
        )
        task_ids = []
        for ordinal in range(3):
            task = await service.create_task(
                subject,
                business_key=f"s5-fairness-{uuid4().hex}",
                workspace_id=ids["workspace"],
                employee_release_id=ids["release"],
                goal=f"Fairness selection fixture {ordinal}",
                risk_level="low",
                artifact_id=ids["artifact"],
                artifact_version=1,
                expected_checksum=checksum,
                require_approval=False,
                reason="Verify SQL reconciliation selection fairness",
                idempotency_key=f"s5-fairness-{uuid4().hex}",
            )
            task_ids.append(task.id)
        async with migration_engine.begin() as connection:
            for ordinal, task_id in enumerate(task_ids):
                # These explicitly synthetic Run rows test only SQL selection, not
                # Temporal execution. Never leave their start requests dispatchable.
                await connection.execute(
                    text(
                        "UPDATE temporal_dispatch_records SET status='rejected', "
                        "last_error_code='integration_fixture_complete' "
                        "WHERE tenant_id=:tenant AND target_id=:task AND kind='start' "
                        "AND status='pending'"
                    ),
                    {"tenant": ids["tenant"], "task": task_id},
                )
                workflow_id = f"gc-s5-fairness-{task_id.hex}"
                run_id = str(uuid4())
                await connection.execute(
                    text(
                        "INSERT INTO workflow_execution_chains "
                        "(tenant_id, task_id, namespace, workflow_id, workflow_type, "
                        "task_queue, first_run_id, current_run_id, current_generation, "
                        "worker_build_id) VALUES "
                        "(:tenant, :task, 'default', :workflow, 'DigitalEmployeeTaskWorkflow', "
                        "'gridcrew.task.workflow.v1', :run, :run, 1, 's5-selection-fixture')"
                    ),
                    {
                        "tenant": ids["tenant"],
                        "task": task_id,
                        "workflow": workflow_id,
                        "run": run_id,
                    },
                )
                await connection.execute(
                    text(
                        "INSERT INTO workflow_execution_runs "
                        "(tenant_id, task_id, run_generation, run_id, worker_build_id, "
                        "started_at) VALUES "
                        "(:tenant, :task, 1, :run, 's5-selection-fixture', :started_at)"
                    ),
                    {
                        "tenant": ids["tenant"],
                        "task": task_id,
                        "run": run_id,
                        "started_at": datetime.now(UTC) - timedelta(days=3 - ordinal),
                    },
                )
                await connection.execute(
                    text(
                        "INSERT INTO execution_projections "
                        "(tenant_id, task_id, state, namespace, workflow_id, run_id, "
                        "run_generation, run_sequence, chain_sequence, progress, source, "
                        "source_event_id, observed_at, synchronized_at, sync_status) VALUES "
                        "(:tenant, :task, 'started', 'default', :workflow, :run, "
                        "1, 1, 1, 0, 'temporal_start_receipt', :source_event, "
                        ":observed_at, :observed_at, 'current')"
                    ),
                    {
                        "tenant": ids["tenant"],
                        "task": task_id,
                        "workflow": workflow_id,
                        "run": run_id,
                        "source_event": f"s5-selection:{run_id}",
                        "observed_at": datetime.now(UTC),
                    },
                )
        store = SqlTemporalDispatchStore.from_engine(application_engine)
        async with application_engine.connect() as connection:
            total_open = await connection.scalar(
                text("SELECT count(*) FROM workflow_execution_runs WHERE close_status IS NULL")
            )
        assert isinstance(total_open, int)
        selected = {}
        order = []
        # Preserve unrelated old test runs. Every original open Run must receive
        # a turn within a bounded sweep, even when the batch size is only two.
        for _ in range((total_open + 1) // 2 + 1):
            for execution in await store.open_executions(limit=2):
                if execution.task_id in task_ids and execution.task_id not in selected:
                    selected[execution.task_id] = execution
                    order.append(execution.task_id)
            if len(selected) == len(task_ids):
                break
        assert order == task_ids
        missing = selected[task_ids[0]]
        await store.mark_history_unavailable(missing)
        async with migration_engine.connect() as connection:
            attempted = await connection.scalar(
                text(
                    "SELECT count(*) FROM workflow_execution_runs "
                    "WHERE tenant_id = :tenant AND task_id = ANY(:task_ids) "
                    "AND last_reconcile_attempt_at IS NOT NULL"
                ),
                {"tenant": ids["tenant"], "task_ids": task_ids},
            )
            missing_row = (
                await connection.execute(
                    text(
                        "SELECT p.state, p.sync_status, r.close_status "
                        "FROM execution_projections p "
                        "JOIN workflow_execution_runs r "
                        "ON r.tenant_id = p.tenant_id AND r.task_id = p.task_id "
                        "AND r.run_id = p.run_id "
                        "WHERE p.tenant_id = :tenant AND p.task_id = :task"
                    ),
                    {"tenant": ids["tenant"], "task": missing.task_id},
                )
            ).one()
        assert attempted == 3
        assert tuple(missing_row) == ("started", "unknown", None)
    finally:
        await application_engine.dispose()
        await migration_engine.dispose()
