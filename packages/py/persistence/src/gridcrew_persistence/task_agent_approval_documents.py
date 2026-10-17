"""Validate one immutable protected approval document; callers must authorize first."""

from uuid import UUID

from gridcrew_application import InvalidMutation, ResourceNotFound
from gridcrew_contracts.task_agent_approval import (
    TaskAgentApprovalDocument,
    TaskAgentApprovalReference,
    task_agent_approval_open_checksum,
    task_agent_approval_subject_checksum,
)
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.models import ActivityOperation, Task
from gridcrew_persistence.task_agent_approval_opening import (
    OPERATION,
    task_agent_approval_id,
    task_agent_approval_operation_id,
)


async def load_approval_document(
    session: AsyncSession, task: Task, operation_id: UUID
) -> tuple[TaskAgentApprovalDocument, TaskAgentApprovalReference]:
    operation = await session.get(ActivityOperation, (task.tenant_id, operation_id))
    if operation is None:
        raise ResourceNotFound("Human subject preparation is unavailable")
    document = TaskAgentApprovalDocument.model_validate(operation.external_receipt)
    request = document.request
    s, c = document.subject, request.decision.inputs.context
    checksum = payload_checksum(document.model_dump(mode="json"))
    identity = task_agent_approval_id(request)
    if (
        operation_id != task_agent_approval_operation_id(request)
        or (
            task.tenant_id,
            task.id,
            task.organization_id,
            task.workspace_id,
            task.employee_release_id,
        )
        != (
            s.scope.tenant_id,
            s.task_id,
            s.scope.organization_id,
            s.scope.workspace_id,
            s.release.object_id,
        )
        or (c.scope, c.owner_id) != (s.scope, task.id)
        or (
            operation.tenant_id,
            operation.operation_id,
            operation.task_id,
            operation.operation_type,
            operation.target_type,
            operation.target_id,
            operation.request_hash,
            operation.result_digest,
            operation.state,
            operation.first_run_id,
            operation.completed_run_id,
        )
        != (
            task.tenant_id,
            task_agent_approval_operation_id(request),
            task.id,
            OPERATION,
            "employee_release",
            task.employee_release_id,
            task_agent_approval_open_checksum(request),
            checksum,
            "applied",
            document.binding.run_id,
            document.binding.run_id,
        )
    ):
        raise InvalidMutation("Human subject differs from its immutable preparation fact")
    return document, TaskAgentApprovalReference(
        operation_id=operation_id,
        approval_id=identity,
        document_checksum=checksum,
        subject_checksum=task_agent_approval_subject_checksum(document, identity),
        round=request.round,
        deadline_at=request.deadline_at,
        risk_level=s.risk_level,
        input_revision_id=s.input_revision_id,
        parent=document.binding,
    )
