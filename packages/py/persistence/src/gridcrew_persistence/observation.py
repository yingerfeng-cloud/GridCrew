"""Bounded, repeatable read-only SQL facts for M2 operational observation."""

from __future__ import annotations

from gridcrew_application import BUILTIN_TASK_WORKFLOW
from gridcrew_application.observation import (
    DispatchObservation,
    ObservationInputs,
    RunObservationTarget,
    ScheduleObservationTarget,
)
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine


class SqlExecutionObservationReader:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def read(
        self, namespace: str, *, max_runs: int = 512, max_schedules: int = 64
    ) -> ObservationInputs:
        if not namespace or not 1 <= max_runs <= 2048 or not 1 <= max_schedules <= 256:
            raise ValueError("Bounded observation scope is required")
        async with self._engine.connect() as connection:
            await connection.execution_options(isolation_level="REPEATABLE READ")
            await connection.execute(text("SET TRANSACTION READ ONLY"))
            await connection.execute(text("SET LOCAL statement_timeout = '2s'"))
            now = await connection.scalar(text("SELECT CURRENT_TIMESTAMP"))
            dispatch = (
                (
                    await connection.execute(
                        text(
                            "SELECT kind,status,count(*) AS count, "
                            "extract(epoch FROM CURRENT_TIMESTAMP-min(created_at)) AS age "
                            "FROM temporal_dispatch_records GROUP BY kind,status"
                        )
                    )
                )
                .mappings()
                .all()
            )
            runs = (
                (
                    await connection.execute(
                        text(
                            "SELECT c.tenant_id,c.task_id,c.namespace,c.workflow_id,r.run_id,"
                            "r.run_generation,c.current_run_id=r.run_id AS current,r.close_status,"
                            "p.run_generation AS projection_generation,"
                            "p.run_sequence AS projection_sequence "
                            "FROM workflow_execution_chains c JOIN workflow_execution_runs r "
                            "ON r.tenant_id=c.tenant_id AND r.task_id=c.task_id "
                            "LEFT JOIN execution_projections p "
                            "ON p.tenant_id=c.tenant_id AND p.task_id=c.task_id "
                            "WHERE c.namespace=:namespace AND c.workflow_type=:workflow_type "
                            "AND (r.closed_at IS NULL OR "
                            "r.closed_at>=CURRENT_TIMESTAMP-INTERVAL '1 hour') "
                            "ORDER BY c.tenant_id,c.task_id,r.run_generation "
                            "LIMIT :limit"
                        ),
                        {
                            "namespace": namespace,
                            "workflow_type": BUILTIN_TASK_WORKFLOW,
                            "limit": max_runs + 1,
                        },
                    )
                )
                .mappings()
                .all()
            )
            # Namespace is owned by the dispatcher configuration; Schedule IDs
            # come only from same-tenant bindings, not arbitrary request input.
            schedules = (
                (
                    await connection.execute(
                        text(
                            "SELECT tenant_id,id,temporal_schedule_id FROM schedule_bindings "
                            "WHERE status!='deleted' ORDER BY tenant_id,id LIMIT :limit"
                        ),
                        {"limit": max_schedules + 1},
                    )
                )
                .mappings()
                .all()
            )
            return ObservationInputs(
                observed_at=now,
                dispatch=tuple(
                    DispatchObservation(row.kind, row.status, row.count, max(0.0, float(row.age)))
                    for row in dispatch
                ),
                runs=tuple(
                    RunObservationTarget(
                        row.tenant_id,
                        row.task_id,
                        row.namespace,
                        row.workflow_id,
                        row.run_id,
                        row.run_generation,
                        row.current,
                        row.close_status,
                        row.projection_generation,
                        row.projection_sequence,
                    )
                    for row in runs[:max_runs]
                ),
                schedules=tuple(
                    ScheduleObservationTarget(row.tenant_id, row.id, row.temporal_schedule_id)
                    for row in schedules[:max_schedules]
                ),
                runs_complete=len(runs) <= max_runs,
                schedules_complete=len(schedules) <= max_schedules,
            )
