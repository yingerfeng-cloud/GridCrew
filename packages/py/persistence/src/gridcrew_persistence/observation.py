"""Bounded, repeatable read-only SQL facts for M2 operational observation."""

from __future__ import annotations

from datetime import timedelta

from gridcrew_application import BUILTIN_TASK_WORKFLOW
from gridcrew_application.observation import (
    DispatchObservation,
    ObservationInputs,
    RunObservationTarget,
    ScheduleObservationTarget,
)
from sqlalchemy import and_, or_, select, text, true
from sqlalchemy.ext.asyncio import AsyncEngine

from gridcrew_persistence.evaluation_dispatch_scope import DispatchScope
from gridcrew_persistence.models import (
    ExecutionProjection,
    WorkflowExecutionChain,
    WorkflowExecutionRun,
)


class SqlExecutionObservationReader:
    def __init__(
        self, engine: AsyncEngine, *, evaluation_scope: DispatchScope | None = None
    ) -> None:
        self._engine = engine
        self._evaluation_scope = evaluation_scope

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
            chain = WorkflowExecutionChain.__table__.alias("c")
            run = WorkflowExecutionRun.__table__.alias("r")
            projection = ExecutionProjection.__table__.alias("p")
            runs = (
                (
                    await connection.execute(
                        select(
                            chain.c.tenant_id,
                            chain.c.task_id,
                            chain.c.namespace,
                            chain.c.workflow_id,
                            run.c.run_id,
                            run.c.run_generation,
                            (chain.c.current_run_id == run.c.run_id).label("current"),
                            run.c.close_status,
                            projection.c.run_generation.label("projection_generation"),
                            projection.c.run_sequence.label("projection_sequence"),
                        )
                        .select_from(
                            chain.join(
                                run,
                                and_(
                                    run.c.tenant_id == chain.c.tenant_id,
                                    run.c.task_id == chain.c.task_id,
                                ),
                            ).outerjoin(
                                projection,
                                and_(
                                    projection.c.tenant_id == chain.c.tenant_id,
                                    projection.c.task_id == chain.c.task_id,
                                ),
                            )
                        )
                        .where(
                            chain.c.namespace == namespace,
                            chain.c.workflow_type == BUILTIN_TASK_WORKFLOW,
                            or_(
                                run.c.closed_at.is_(None),
                                run.c.closed_at >= now - timedelta(hours=1),
                            ),
                            self._evaluation_scope.tasks(chain.c.tenant_id, chain.c.task_id)
                            if self._evaluation_scope is not None
                            else true(),
                        )
                        .order_by(chain.c.tenant_id, chain.c.task_id, run.c.run_generation)
                        .limit(max_runs + 1)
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
