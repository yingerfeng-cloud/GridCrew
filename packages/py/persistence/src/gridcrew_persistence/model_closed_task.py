"""Read the existing Temporal closure projection; never advance a Task from SQL."""

from uuid import UUID

from gridcrew_application.model_cost_collection import ModelTestCostUnavailable
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.models import WorkflowExecutionChain, WorkflowExecutionRun


async def closed_model_task(
    session: AsyncSession, tenant: UUID, task_id: UUID
) -> WorkflowExecutionRun:
    chain = await session.scalar(
        select(WorkflowExecutionChain)
        .where(
            WorkflowExecutionChain.tenant_id == tenant,
            WorkflowExecutionChain.task_id == task_id,
        )
        .with_for_update()
    )
    runs = tuple(
        await session.scalars(
            select(WorkflowExecutionRun).where(
                WorkflowExecutionRun.tenant_id == tenant,
                WorkflowExecutionRun.task_id == task_id,
            )
        )
    )
    if (
        chain is None
        or not runs
        or any(r.close_status is None or r.closed_at is None for r in runs)
        or not any(
            r.run_id == chain.current_run_id
            and r.run_generation == chain.current_generation
            and r.close_status in {"completed", "failed", "cancelled", "terminated", "timed_out"}
            for r in runs
        )
    ):
        raise ModelTestCostUnavailable(
            "Unfinished Task retains funds for later attempts or unknown charges"
        )
    return next(
        r
        for r in runs
        if r.run_id == chain.current_run_id and r.run_generation == chain.current_generation
    )
