"""Capture a complete registration in the existing projection transaction; no dispatch."""

import json
from datetime import UTC, datetime

from gridcrew_application import ResourceConflict
from gridcrew_contracts.assembly import AssetScopeContract
from gridcrew_contracts.execution import PrepareTaskActivityResult, RecordTaskResultInput
from gridcrew_contracts.task_agent_registration import (
    REGISTRATION_OPERATION,
    TaskAgentResultRegistration,
    task_registration_operation_id,
)
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.models import ActivityOperation, ExecutionTimelineEvent, Task
from gridcrew_persistence.task_agent_control_facts import TaskAgentControlContext


def read_registration_document(row: ActivityOperation, task: Task) -> TaskAgentResultRegistration:
    try:
        doc = TaskAgentResultRegistration.model_validate(row.external_receipt)
    except ValueError:
        raise ResourceConflict("Original Task result registration is invalid") from None
    request = doc.request.request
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
        doc.scope,
    ) != (
        task.tenant_id,
        task.id,
        task_registration_operation_id(task.tenant_id, task.id),
        REGISTRATION_OPERATION,
        "task",
        task.id,
        "applied",
        payload_checksum(doc.request.model_dump(mode="json")),
        payload_checksum(doc.model_dump(mode="json")),
        doc.run_id,
        doc.run_id,
        1,
        doc.registered_at,
        AssetScopeContract(
            tenant_id=task.tenant_id,
            organization_id=task.organization_id,
            workspace_id=task.workspace_id,
        ),
    ) or (request.tenant_id, request.task_id) != (task.tenant_id, task.id):
        raise ResourceConflict("Original Task result registration metadata differs")
    return doc


async def capture_result_registration(
    session: AsyncSession,
    context: TaskAgentControlContext,
    payload: RecordTaskResultInput,
    result: PrepareTaskActivityResult,
    *,
    input_revision: int,
    source_event_id: str,
) -> None:
    """Caller holds the original delivery/chain locks and has rechecked actual bytes/IAM."""
    task = context.task
    identity = task_registration_operation_id(task.tenant_id, task.id)
    row = await session.scalar(
        select(ActivityOperation)
        .where(
            ActivityOperation.tenant_id == task.tenant_id,
            ActivityOperation.operation_id == identity,
        )
        .execution_options(populate_existing=True)
    )
    if row is not None:
        original = read_registration_document(row, task)
        if (
            original.request,
            original.result,
            original.actor_principal_id,
            original.namespace,
            original.workflow_id,
            original.run_id,
            original.workflow_build_id,
            original.input_revision,
        ) != (
            payload,
            result,
            context.actor.id,
            context.chain.namespace,
            context.chain.workflow_id,
            context.run.run_id,
            context.chain.worker_build_id,
            input_revision,
        ):
            raise ResourceConflict("Task result registration reused a different original request")
        return
    previous = await session.scalar(
        select(ExecutionTimelineEvent).where(
            ExecutionTimelineEvent.tenant_id == task.tenant_id,
            ExecutionTimelineEvent.source_event_id == source_event_id,
        )
    )
    if previous is not None:
        # Old successful calls never captured this private document. Do not turn
        # a later retry into a manufactured original or rewrite its old receipt.
        return
    doc = TaskAgentResultRegistration(
        operation_id=identity,
        scope=AssetScopeContract(
            tenant_id=task.tenant_id,
            organization_id=task.organization_id,
            workspace_id=task.workspace_id,
        ),
        actor_principal_id=context.actor.id,
        namespace=context.chain.namespace,
        workflow_id=context.chain.workflow_id,
        run_id=context.run.run_id,
        workflow_build_id=context.chain.worker_build_id,
        input_revision=input_revision,
        registered_at=datetime.now(UTC),
        request=payload,
        result=result,
    )
    if len(json.dumps(doc.model_dump(mode="json"), ensure_ascii=False).encode()) > 262144:
        raise ResourceConflict("Task result registration exceeds its complete byte bound")
    session.add(
        ActivityOperation(
            tenant_id=task.tenant_id,
            operation_id=identity,
            task_id=task.id,
            operation_type=REGISTRATION_OPERATION,
            target_type="task",
            target_id=task.id,
            request_hash=payload_checksum(payload.model_dump(mode="json")),
            state="applied",
            external_receipt=doc.model_dump(mode="json"),
            result_digest=payload_checksum(doc.model_dump(mode="json")),
            first_run_id=doc.run_id,
            completed_run_id=doc.run_id,
            attempt_count=1,
            outcome_verified_at=doc.registered_at,
        )
    )
    await session.flush()
