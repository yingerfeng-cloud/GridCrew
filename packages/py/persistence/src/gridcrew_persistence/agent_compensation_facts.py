"""Read actual Agent cleanup completion for the original recovery command receipt."""

from uuid import NAMESPACE_URL, UUID, uuid5

from gridcrew_application import ResourceConflict
from gridcrew_application.task_delivery import task_delivery_operation_id
from gridcrew_contracts import CompensateTaskResult
from gridcrew_contracts.task_agent_compensation import (
    AGENT_COMPENSATION_KIND,
    AGENT_COMPENSATION_SOURCE,
    TaskAgentCompensationEvidence,
)
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.models import CompensationReceipt, Evidence
from gridcrew_persistence.task_agent_control_facts import (
    completed_task_control_context,
    delivered_facts,
    task_delivery_operation,
)


async def read_agent_compensation(
    session: AsyncSession,
    tenant_id: UUID,
    task_id: UUID,
    *,
    namespace: str,
    workflow_id: str,
    run_id: str,
) -> CompensateTaskResult:
    operation_id = task_delivery_operation_id(tenant_id, task_id)
    action = "abandon_agent_delivery"
    compensation_id = uuid5(
        NAMESPACE_URL, f"gridcrew/task/agent-delivery/{operation_id}/{action}/v1"
    )
    evidence_id = uuid5(compensation_id, "agent-compensation-evidence")
    row = await session.get(Evidence, evidence_id)
    if row is None:
        raise ResourceConflict("Agent recovery has no protected ordered cleanup completion")
    document = TaskAgentCompensationEvidence.model_validate(row.verification_details)
    request, completion = document.task_request, document.completion
    if (
        request.tenant_id,
        request.task_id,
        document.namespace,
        document.workflow_id,
        document.run_id,
    ) != (
        tenant_id,
        task_id,
        namespace,
        workflow_id,
        run_id,
    ) or (completion.original_operation_id, completion.compensation_operation_id) != (
        operation_id,
        compensation_id,
    ):
        raise ResourceConflict("Agent cleanup proof belongs to another original Task Run")
    context = await completed_task_control_context(
        session,
        request,
        namespace=namespace,
        workflow_id=workflow_id,
        run_id=run_id,
    )
    operation = await task_delivery_operation(session, context)
    receipt = await session.scalar(
        select(CompensationReceipt).where(
            CompensationReceipt.tenant_id == tenant_id,
            CompensationReceipt.compensation_operation_id == compensation_id,
        )
    )
    facts = await delivered_facts(session, context, operation)
    expected_hash = payload_checksum(
        {
            "tenant_id": str(tenant_id),
            "task_id": str(task_id),
            "original_operation_id": str(operation_id),
            "action": action,
        }
    )
    if (
        operation is None
        or operation.state != "compensated"
        or receipt is None
        or (
            receipt.task_id,
            receipt.original_operation_id,
            receipt.action,
            receipt.request_hash,
            receipt.result,
            receipt.result_digest,
            receipt.performed_by,
        )
        != (
            task_id,
            operation_id,
            action,
            expected_hash,
            "completed",
            payload_checksum(completion.model_dump(mode="json")),
            context.actor.id,
        )
        or (completion.output_artifact_id, completion.evidence_id)
        != (
            facts.result.output_artifact_id if facts is not None else None,
            facts.result.evidence_id if facts is not None else None,
        )
        or (facts is not None and facts.artifact.status != "disabled")
        or (
            completion.outcome != "manual_handled"
            and completion.outcome != ("abandoned" if facts else "no_delivery")
        )
        or (
            row.tenant_id,
            row.organization_id,
            row.workspace_id,
            row.source_kind,
            row.source,
            row.checksum,
            row.verification_status,
            row.request_id,
            row.actor_id,
            row.service_or_model_version,
            row.data_time,
            row.schema_version,
        )
        != (
            tenant_id,
            context.task.organization_id,
            context.task.workspace_id,
            AGENT_COMPENSATION_KIND,
            AGENT_COMPENSATION_SOURCE,
            payload_checksum(document.model_dump(mode="json")),
            "verified",
            str(compensation_id),
            context.actor.id,
            document.profile,
            document.recorded_at,
            1,
        )
        or document.actor_principal_id != context.actor.id
    ):
        raise ResourceConflict("Agent recovery cleanup completion facts cannot be verified")
    return completion
