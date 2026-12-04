"""Close only owned pending Agent rounds after actual native child cancellation."""

from datetime import UTC, datetime
from uuid import UUID, uuid5

from gridcrew_application import ActorContext, ResourceConflict
from gridcrew_application.approval_cancellation import NativeApprovalCancellationVerifier
from gridcrew_contracts import TaskWorkflowInput
from gridcrew_contracts.model_execution import ModelExecutionBinding
from gridcrew_contracts.task_agent_approval_cancellation import TaskAgentApprovalCancellation
from gridcrew_contracts.task_agent_approval_round import (
    agent_approval_round_checksum,
    agent_approval_workflow_input,
)
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.models import (
    ActivityOperation,
    Approval,
    ApprovalDecision,
    ApprovalRound,
    AuditEvent,
    OutboxEvent,
    Task,
)
from gridcrew_persistence.task_agent_approval_documents import load_approval_document
from gridcrew_persistence.task_agent_control_facts import TaskAgentControlContext

OPERATION = "task_agent_approval_cancel"
ACTION = "approval:agent_round_cancelled"
POLICY = "m3:owned-approval-cancellation-v1"


def cancellation_operation_id(approval_id: UUID, round: int, child_run_id: str) -> UUID:
    return uuid5(approval_id, f"round:{round}:cancel:{child_run_id}")


class SqlTaskAgentApprovalCancellation:
    def __init__(self, native: NativeApprovalCancellationVerifier | None) -> None:
        self.native = native

    async def close(
        self,
        session: AsyncSession,
        context: TaskAgentControlContext,
        request: TaskWorkflowInput,
        actor: ActorContext,
    ) -> None:
        task = context.task
        if (request.tenant_id, request.task_id) != (task.tenant_id, task.id):
            raise ResourceConflict("Agent cancellation cannot adopt a different Task")
        # The opening writer shares this lock, so a late opening commit cannot
        # create a pending round after this compensation transaction observes none.
        locked = await session.scalar(
            select(Task)
            .where(
                Task.tenant_id == task.tenant_id,
                Task.id == task.id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if locked is None:
            raise ResourceConflict("Owned Task is unavailable for approval cancellation")
        rows = (
            await session.scalars(
                select(ApprovalRound)
                .join(
                    Approval,
                    (Approval.tenant_id == ApprovalRound.tenant_id)
                    & (Approval.id == ApprovalRound.approval_id),
                )
                .where(
                    ApprovalRound.tenant_id == task.tenant_id,
                    Approval.tenant_id == task.tenant_id,
                    Approval.task_id == task.id,
                    Approval.approval_type == "agent_plan",
                    ApprovalRound.target_action == "task:execute_agent_plan",
                    ApprovalRound.status_view.in_(("pending", "cancelled")),
                )
                .order_by(ApprovalRound.approval_id, ApprovalRound.round)
                .with_for_update(of=ApprovalRound)
                .limit(65)
            )
        ).all()
        if not rows:
            return
        if len(rows) > 64 or self.native is None:
            raise ResourceConflict("Agent approval cancellation requires bounded native evidence")
        chain = context.chain
        binding = ModelExecutionBinding(
            namespace=chain.namespace,
            workflow_id=chain.workflow_id,
            run_id=chain.current_run_id,
            run_generation=chain.current_generation,
            workflow_type=chain.workflow_type,
            workflow_task_queue=chain.task_queue,
            workflow_build_id=chain.worker_build_id,
        )
        if (
            request.tenant_id,
            request.task_id,
            request.run_generation,
            actor.tenant_id,
            actor.principal_id,
        ) != (task.tenant_id, task.id, binding.run_generation, task.tenant_id, context.actor.id):
            raise ResourceConflict("Agent approval cancellation has a different owned Task")
        await self.native.verify_task(binding, request)
        for row in rows:
            # Cancellation is an owned negative fact. Current source revocation,
            # identity disablement and risk changes cannot erase a real cancellation.
            document, reference = await load_approval_document(
                session, task, uuid5(row.approval_id, f"round:{row.round}")
            )
            frame = agent_approval_workflow_input(document, reference)
            if (
                frame.parent != binding
                or frame.execution_principal_id != context.actor.id
                or (
                    row.tenant_id,
                    row.approval_id,
                    row.round,
                    row.child_workflow_id,
                    row.target_action,
                    row.subject_digest,
                    row.input_revision_id,
                    row.risk_level,
                    row.approver_principal_id,
                    row.escalation_principal_id,
                    row.deadline_at,
                    row.artifact_id,
                    row.artifact_version,
                )
                != (
                    task.tenant_id,
                    frame.approval_id,
                    frame.round,
                    frame.child_workflow_id,
                    frame.target_action,
                    frame.subject_digest,
                    frame.input_revision_id,
                    frame.risk_level,
                    frame.approver_principal_id,
                    frame.escalation_principal_id,
                    frame.deadline_at,
                    None,
                    None,
                )
            ):
                raise ResourceConflict("Agent cancellation round differs from its exact subject")
            winner = await session.scalar(
                select(ApprovalDecision).where(
                    ApprovalDecision.tenant_id == task.tenant_id,
                    ApprovalDecision.approval_id == row.approval_id,
                    ApprovalDecision.round == row.round,
                )
            )
            if winner is not None:
                raise ResourceConflict(
                    "An actual human decision cannot be replaced by cancellation"
                )
            cancelled_at = await self.native.cancelled_at(frame, row.child_run_id)
            identity = cancellation_operation_id(row.approval_id, row.round, row.child_run_id)
            operation = await session.get(ActivityOperation, (task.tenant_id, identity))
            now = datetime.now(UTC)
            if operation is not None:
                old = TaskAgentApprovalCancellation.model_validate(operation.external_receipt)
                now = old.recorded_at
            fact = TaskAgentApprovalCancellation(
                tenant_id=task.tenant_id,
                task_id=task.id,
                approval_id=row.approval_id,
                round=row.round,
                subject_digest=frame.subject_digest,
                frame_checksum=agent_approval_round_checksum(frame),
                preparation_checksum=reference.document_checksum,
                parent=binding,
                child_workflow_id=row.child_workflow_id,
                child_run_id=row.child_run_id,
                operation_id=identity,
                audit_id=uuid5(identity, "audit"),
                event_id=uuid5(identity, "event"),
                cancelled_at=cancelled_at,
                recorded_at=now,
            )
            body = fact.model_dump(mode="json")
            digest = payload_checksum(body)
            audit = await session.get(AuditEvent, fact.audit_id)
            event = await session.get(OutboxEvent, fact.event_id)
            key = f"task-agent-approval-cancel:{identity}"
            if operation is not None:
                if (
                    row.status_view != "cancelled"
                    or audit is None
                    or event is None
                    or (
                        operation.tenant_id,
                        operation.task_id,
                        operation.operation_id,
                        operation.operation_type,
                        operation.target_type,
                        operation.target_id,
                        operation.request_hash,
                        operation.state,
                        operation.external_receipt,
                        operation.result_digest,
                        operation.first_run_id,
                        operation.completed_run_id,
                    )
                    != (
                        task.tenant_id,
                        task.id,
                        identity,
                        OPERATION,
                        "approval",
                        row.approval_id,
                        fact.frame_checksum,
                        "applied",
                        body,
                        digest,
                        binding.run_id,
                        binding.run_id,
                    )
                    or (
                        audit.tenant_id,
                        audit.organization_id,
                        audit.workspace_id,
                        audit.actor_id,
                        audit.actor_type,
                        audit.action,
                        audit.object_type,
                        audit.object_id,
                        audit.before_summary,
                        audit.after_summary,
                        audit.result,
                        audit.policy_versions,
                    )
                    != (
                        task.tenant_id,
                        task.organization_id,
                        task.workspace_id,
                        actor.principal_id,
                        actor.actor_type.value,
                        ACTION,
                        "approval",
                        row.approval_id,
                        {"round": row.round, "status_view": "pending"},
                        body,
                        "success",
                        [POLICY],
                    )
                    or (
                        event.tenant_id,
                        event.organization_id,
                        event.workspace_id,
                        event.actor_id,
                        event.actor_type,
                        event.event_type,
                        event.idempotency_key,
                        event.aggregate_type,
                        event.aggregate_id,
                        event.aggregate_version,
                        event.payload,
                    )
                    != (
                        task.tenant_id,
                        task.organization_id,
                        task.workspace_id,
                        actor.principal_id,
                        actor.actor_type.value,
                        "gridcrew.approval.agent_round_cancelled.v1",
                        key,
                        "approval",
                        row.approval_id,
                        row.round,
                        {
                            "aggregate_id": str(row.approval_id),
                            "request_digest": fact.frame_checksum,
                            "result": body,
                        },
                    )
                ):
                    raise ResourceConflict("Agent cancellation receipt or audit graph changed")
            else:
                if row.status_view != "pending" or audit is not None or event is not None:
                    raise ResourceConflict("Agent cancellation cannot repair orphaned closed facts")
                row.status_view = "cancelled"
                session.add(
                    ActivityOperation(
                        tenant_id=task.tenant_id,
                        operation_id=identity,
                        task_id=task.id,
                        operation_type=OPERATION,
                        target_type="approval",
                        target_id=row.approval_id,
                        request_hash=fact.frame_checksum,
                        state="applied",
                        external_receipt=body,
                        result_digest=digest,
                        first_run_id=binding.run_id,
                        completed_run_id=binding.run_id,
                        attempt_count=1,
                        outcome_verified_at=now,
                    )
                )
                session.add(
                    AuditEvent(
                        id=fact.audit_id,
                        tenant_id=task.tenant_id,
                        organization_id=task.organization_id,
                        workspace_id=task.workspace_id,
                        actor_id=actor.principal_id,
                        actor_type=actor.actor_type.value,
                        action=ACTION,
                        object_type="approval",
                        object_id=row.approval_id,
                        before_summary={"round": row.round, "status_view": "pending"},
                        after_summary=body,
                        reason="Temporal observed cancellation of owned Agent child",
                        result="success",
                        policy_versions=[POLICY],
                        schema_version=1,
                        correlation_id=request.correlation_id,
                        trace_id=request.trace_id,
                        occurred_at=now,
                    )
                )
                session.add(
                    OutboxEvent(
                        event_id=fact.event_id,
                        event_type="gridcrew.approval.agent_round_cancelled.v1",
                        schema_version=1,
                        tenant_id=task.tenant_id,
                        organization_id=task.organization_id,
                        workspace_id=task.workspace_id,
                        actor_id=actor.principal_id,
                        actor_type=actor.actor_type.value,
                        occurred_at=now,
                        producer="gridcrew-worker-tool",
                        correlation_id=request.correlation_id,
                        causation_id=None,
                        trace_id=request.trace_id,
                        idempotency_key=key,
                        aggregate_type="approval",
                        aggregate_id=row.approval_id,
                        aggregate_version=row.round,
                        payload={
                            "aggregate_id": str(row.approval_id),
                            "request_digest": fact.frame_checksum,
                            "result": body,
                        },
                        status="pending",
                        attempt_count=0,
                        available_at=now,
                    )
                )
                await session.flush()
            await self.native.verify_task(binding, request)
            if await self.native.cancelled_at(frame, row.child_run_id) != cancelled_at:
                raise ResourceConflict("Native approval cancellation changed during projection")
        current = await session.scalar(
            select(Task)
            .where(
                Task.tenant_id == task.tenant_id,
                Task.id == task.id,
            )
            .execution_options(populate_existing=True)
        )
        if current is None or (
            current.organization_id,
            current.workspace_id,
            current.employee_release_id,
        ) != (
            document.subject.scope.organization_id,
            document.subject.scope.workspace_id,
            document.subject.release.object_id,
        ):
            raise ResourceConflict("Owned Task scope changed during approval cancellation")
