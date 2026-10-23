"""Save actual control-return facts with their existing transaction, retaining prior receipts."""

import json
from datetime import UTC, datetime

from gridcrew_application import ResourceConflict
from gridcrew_contracts.assembly import AssetScopeContract
from gridcrew_contracts.execution import (
    CompensateTaskResult,
    MarkTaskCompensationPendingInput,
    TaskWorkflowInput,
)
from gridcrew_contracts.task_agent_control_completion import (
    CONTROL_COMPLETION_OPERATION,
    ControlKind,
    DeliveryState,
    TaskAgentControlCompletion,
    control_completion_id,
)
from gridcrew_domain.assembly import payload_checksum
from pydantic import TypeAdapter
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.models import ActivityOperation, Task
from gridcrew_persistence.task_agent_control_facts import TaskAgentControlContext


def read_control_completion(row: ActivityOperation, task: Task) -> TaskAgentControlCompletion:
    try:
        doc = TaskAgentControlCompletion.model_validate(row.external_receipt)
    except ValueError:
        raise ResourceConflict("Original Task control completion is invalid") from None
    request = doc.task_request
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
        doc.operation_id,
        CONTROL_COMPLETION_OPERATION,
        "task",
        task.id,
        "applied",
        payload_checksum(doc.request.model_dump(mode="json")),
        payload_checksum(doc.model_dump(mode="json")),
        doc.run_id,
        doc.run_id,
        1,
        doc.observed_at,
        AssetScopeContract(
            tenant_id=task.tenant_id,
            organization_id=task.organization_id,
            workspace_id=task.workspace_id,
        ),
    ) or (request.tenant_id, request.task_id) != (task.tenant_id, task.id):
        raise ResourceConflict("Original Task control completion metadata differs")
    return doc


async def capture_control_completion(
    session: AsyncSession,
    context: TaskAgentControlContext,
    kind: ControlKind,
    request: TaskWorkflowInput,
    operation: ActivityOperation,
    result: CompensateTaskResult | None,
    *,
    native_activity_id: str | None = None,
) -> None:
    # Called only after the original control has validated its actual facts and
    # while its existing delivery/chain locks and transaction are still held.
    task = context.task
    payload = (
        request
        if kind == "compensate"
        else MarkTaskCompensationPendingInput(
            request=request, failure_code="compensation_activity_failed"
        )
    )
    identity = control_completion_id(
        kind, request, context.chain.namespace, context.chain.workflow_id, context.run.run_id
    )
    previous = await session.scalar(
        select(ActivityOperation)
        .where(
            ActivityOperation.tenant_id == task.tenant_id,
            ActivityOperation.operation_id == identity,
        )
        .execution_options(populate_existing=True)
    )
    if previous is not None:
        original = read_control_completion(previous, task)
        if (
            original.kind,
            original.request,
            original.result,
            original.actor_principal_id,
            original.namespace,
            original.workflow_id,
            original.run_id,
            original.workflow_build_id,
            original.release_checksum,
            original.activity_id,
        ) != (
            kind,
            payload,
            result,
            context.actor.id,
            context.chain.namespace,
            context.chain.workflow_id,
            context.run.run_id,
            context.chain.worker_build_id,
            context.release.checksum,
            native_activity_id,
        ):
            raise ResourceConflict(
                "Task control completion reused a different original request or return"
            )
        # An older pending return remains a historical observation even after
        # later compensation. Neither its delivery_state nor time is rewritten.
        return
    doc = TaskAgentControlCompletion(
        kind=kind,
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
        release_checksum=context.release.checksum,
        activity_id=native_activity_id,
        observed_at=datetime.now(UTC),
        delivery_state=TypeAdapter(DeliveryState).validate_python(operation.state, strict=True),
        request=payload,
        result=result,
    )
    if len(json.dumps(doc.model_dump(mode="json"), ensure_ascii=False).encode()) > 262144:
        raise ResourceConflict("Task control completion exceeds its complete byte bound")
    session.add(
        ActivityOperation(
            tenant_id=task.tenant_id,
            operation_id=identity,
            task_id=task.id,
            operation_type=CONTROL_COMPLETION_OPERATION,
            target_type="task",
            target_id=task.id,
            request_hash=payload_checksum(payload.model_dump(mode="json")),
            state="applied",
            external_receipt=doc.model_dump(mode="json"),
            result_digest=payload_checksum(doc.model_dump(mode="json")),
            first_run_id=doc.run_id,
            completed_run_id=doc.run_id,
            attempt_count=1,
            outcome_verified_at=doc.observed_at,
        )
    )
    await session.flush()
