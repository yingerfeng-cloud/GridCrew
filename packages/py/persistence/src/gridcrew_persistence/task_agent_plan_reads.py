"""Capture the actual plan return in its final verified read transaction."""

import json
from datetime import UTC, datetime

from gridcrew_application import ResourceConflict
from gridcrew_contracts.model_execution import ModelExecutionBinding
from gridcrew_contracts.task_agent import TaskAgentDecisionRequest, TaskAgentPlan
from gridcrew_contracts.task_agent_plan_read import (
    PLAN_READ_OPERATION,
    TaskAgentPlanRead,
    plan_read_operation_id,
)
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.models import ActivityOperation, Task


def read_plan_document(row: ActivityOperation, task: Task) -> TaskAgentPlanRead:
    try:
        doc = TaskAgentPlanRead.model_validate(row.external_receipt)
    except ValueError:
        raise ResourceConflict("Original Task plan read is invalid") from None
    c = doc.request.inputs.context
    if (
        row.tenant_id,
        row.task_id,
        row.operation_id,
        row.operation_type,
        row.target_type,
        row.target_id,
        row.state,
        row.request_hash,
        row.result_digest,
        row.first_run_id,
        row.completed_run_id,
        row.attempt_count,
        row.outcome_verified_at,
        c.scope.tenant_id,
        c.scope.organization_id,
        c.scope.workspace_id,
        doc.request.task_id,
    ) != (
        task.tenant_id,
        task.id,
        doc.operation_id,
        PLAN_READ_OPERATION,
        "task",
        task.id,
        "applied",
        payload_checksum(doc.request.model_dump(mode="json")),
        payload_checksum(doc.model_dump(mode="json")),
        doc.binding.run_id,
        doc.binding.run_id,
        1,
        doc.observed_at,
        task.tenant_id,
        task.organization_id,
        task.workspace_id,
        task.id,
    ):
        raise ResourceConflict("Original Task plan read metadata differs")
    return doc


async def capture_plan_read(
    session: AsyncSession,
    task: Task,
    request: TaskAgentDecisionRequest,
    result: TaskAgentPlan,
    binding: ModelExecutionBinding,
    activity_id: str,
) -> None:
    # Caller holds the existing Task row and has just repeated source/IAM/native
    # verification. This records a return; it grants no new execution authority.
    identity = plan_read_operation_id(request.tenant_id, request.task_id, binding, activity_id)
    row = await session.scalar(
        select(ActivityOperation)
        .where(
            ActivityOperation.tenant_id == request.tenant_id,
            ActivityOperation.operation_id == identity,
        )
        .execution_options(populate_existing=True)
    )
    if row is not None:
        original = read_plan_document(row, task)
        if (original.request, original.result, original.binding, original.activity_id) != (
            request,
            result,
            binding,
            activity_id,
        ):
            raise ResourceConflict("Task plan read reused a different original request or return")
        return
    doc = TaskAgentPlanRead(
        operation_id=identity,
        request=request,
        result=result,
        binding=binding,
        activity_id=activity_id,
        observed_at=datetime.now(UTC),
    )
    if len(json.dumps(doc.model_dump(mode="json"), ensure_ascii=False).encode()) > 262144:
        raise ResourceConflict("Original Task plan read exceeds its complete byte bound")
    session.add(
        ActivityOperation(
            tenant_id=request.tenant_id,
            task_id=request.task_id,
            operation_id=identity,
            operation_type=PLAN_READ_OPERATION,
            target_type="task",
            target_id=request.task_id,
            state="applied",
            request_hash=payload_checksum(request.model_dump(mode="json")),
            result_digest=payload_checksum(doc.model_dump(mode="json")),
            external_receipt=doc.model_dump(mode="json"),
            first_run_id=binding.run_id,
            completed_run_id=binding.run_id,
            attempt_count=1,
            outcome_verified_at=doc.observed_at,
        )
    )
    await session.flush()
