"""Consume actual positive decisions under current native execution; no new model calls."""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from gridcrew_application import InvalidMutation, ResourceNotFound
from gridcrew_application.agent_decisions import CheckedAgentDecision
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.model_execution import ModelExecutionBinding
from gridcrew_contracts.task_agent import (
    TaskAgentDeliveryRequest,
    TaskAgentPlan,
    TaskAgentStepRequest,
)
from gridcrew_contracts.task_agent_approval_round import agent_approval_workflow_input
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.agent_decision_evidence import SqlAgentDecisionEvidence
from gridcrew_persistence.approval_activities import _outcome_from_decision
from gridcrew_persistence.input_activities import _latest_revision
from gridcrew_persistence.models import (
    ApprovalDecision,
    ApprovalRound,
    CommandReceipt,
    Task,
    TaskCommand,
    WorkflowExecutionChain,
)
from gridcrew_persistence.task_agent_approval_documents import load_approval_document
from gridcrew_persistence.task_agent_approval_rounds import SqlTaskAgentApprovalSubjects


class _ApprovedSourceProof:
    def __init__(
        self,
        request: TaskAgentStepRequest | TaskAgentDeliveryRequest,
        binding: ModelExecutionBinding,
        verify: Callable[[ModelExecutionBinding], Awaitable[None]],
    ) -> None:
        self.request, self.binding, self.verify_current = request, binding, verify

    async def verify(self, binding: ModelExecutionBinding, request: ModelCallRequest) -> None:
        if (
            binding != self.binding
            or ModelCallInputs.model_validate(
                request.model_dump(exclude={"call_key", "request_hash", "budget_reservation_id"})
            )
            != self.request.decision.inputs
        ):
            raise InvalidMutation("Approved source differs from its original model inputs")
        await self.verify_current(binding)


class SqlTaskAgentApprovedPlans:
    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], decisions: SqlAgentDecisionEvidence
    ) -> None:
        self.sessions = sessions
        self.subjects = SqlTaskAgentApprovalSubjects(decisions, decisions._authorization, None)

    async def read(
        self,
        request: TaskAgentStepRequest | TaskAgentDeliveryRequest,
        verify: Callable[[ModelExecutionBinding], Awaitable[None]],
    ) -> tuple[TaskAgentPlan, CheckedAgentDecision, ModelExecutionBinding]:
        ref = request.approval
        if ref is None:
            raise InvalidMutation("Approved source requires its actual continuation reference")
        c = request.decision.inputs.context
        async with self.sessions() as session:
            task = await session.scalar(
                select(Task).where(Task.tenant_id == c.scope.tenant_id, Task.id == c.owner_id)
            )
            if task is None:
                raise ResourceNotFound("Approved Task is unavailable")
            original_task = (
                task.tenant_id,
                task.id,
                task.organization_id,
                task.workspace_id,
                task.employee_release_id,
                task.input_digest,
                task.risk_level,
                payload_checksum(task.input_manifest),
                task.requester_principal_id,
                task.owner_principal_id,
            )
            await self.subjects._authorize(
                session, task, ref.approval_id, escalated=ref.escalation_origin is not None
            )
            chain = await session.get(WorkflowExecutionChain, (task.tenant_id, task.id))
            if chain is None or chain.current_generation != c.run_generation:
                raise InvalidMutation("Approved Task has no current registered execution")
            binding = ModelExecutionBinding(
                namespace=chain.namespace,
                workflow_id=chain.workflow_id,
                run_id=chain.current_run_id,
                run_generation=chain.current_generation,
                workflow_type=chain.workflow_type,
                workflow_task_queue=chain.task_queue,
                workflow_build_id=chain.worker_build_id,
            )
            await verify(binding)
            document, stored = await load_approval_document(
                session, task, ref.preparation_operation_id
            )
            frame = agent_approval_workflow_input(document, stored)
            wait_started = (
                document.escalation_origin.paused_at
                if document.escalation_origin is not None
                else document.prepared_at
            )
            if (
                request.decision != document.request.decision
                or ref.escalation_origin != document.escalation_origin
                or binding != frame.parent
                or (
                    ref.approval_id,
                    ref.round,
                    ref.subject_digest,
                    ref.preparation_checksum,
                    ref.plan_checksum,
                    ref.child_workflow_id,
                    ref.original_deadline,
                    ref.approval_deadline,
                )
                != (
                    frame.approval_id,
                    frame.round,
                    frame.subject_digest,
                    stored.document_checksum,
                    document.subject.plan_checksum,
                    frame.child_workflow_id,
                    request.decision.inputs.deadline,
                    frame.deadline_at,
                )
                or document.prepared_at > ref.resumed_at
                or not wait_started
                <= ref.paused_at
                <= ref.resumed_at
                <= datetime.now(UTC)
                < ref.deadline
            ):
                raise InvalidMutation(
                    "Approved execution differs from its original prepared subject"
                )
            revision = await _latest_revision(session, task)
            if (frame.input_digest, frame.input_revision_id) != (
                (revision.input_digest, revision.id) if revision else (task.input_digest, None)
            ):
                raise InvalidMutation("Approved execution targets superseded inputs")
            round_row = await session.scalar(
                select(ApprovalRound).where(
                    ApprovalRound.tenant_id == task.tenant_id,
                    ApprovalRound.approval_id == ref.approval_id,
                    ApprovalRound.round == ref.round,
                )
            )
            decision = await session.scalar(
                select(ApprovalDecision).where(
                    ApprovalDecision.tenant_id == task.tenant_id,
                    ApprovalDecision.approval_id == ref.approval_id,
                    ApprovalDecision.round == ref.round,
                )
            )
            if round_row is None or decision is None:
                raise ResourceNotFound("Actual positive approval decision is unavailable")
            outcome = _outcome_from_decision(round_row, decision)
            if (
                round_row.child_workflow_id,
                round_row.child_run_id,
                round_row.subject_digest,
                round_row.target_action,
                round_row.input_revision_id,
                round_row.risk_level,
                round_row.approver_principal_id,
                round_row.escalation_principal_id,
                round_row.deadline_at,
            ) != (
                ref.child_workflow_id,
                ref.child_run_id,
                frame.subject_digest,
                frame.target_action,
                frame.input_revision_id,
                frame.risk_level,
                frame.approver_principal_id,
                frame.escalation_principal_id,
                frame.deadline_at,
            ) or (
                outcome.decision not in {"approved", "conditionally_approved"}
                or round_row.status_view != outcome.decision
                or outcome.decided_by != frame.approver_principal_id
                or not ref.paused_at <= outcome.decided_at <= ref.resumed_at
                or outcome.decided_at >= frame.deadline_at
                or payload_checksum(outcome.model_dump(mode="json")) != ref.outcome_checksum
                or decision.authorization_result.get("allowed") is not True
                or decision.authorization_result.get("subject_digest") != frame.subject_digest
                or not decision.policy_versions
            ):
                raise InvalidMutation(
                    "Actual approval outcome does not authorize this continuation"
                )
            conditions = outcome.conditions
            if (ref.max_output_bytes, ref.require_source_checksum) != (
                conditions.max_output_bytes if conditions else None,
                conditions.require_source_checksum if conditions else None,
            ) or (
                ref.require_source_checksum is not None
                and ref.require_source_checksum
                not in {s.checksum for s in document.subject.sources}
            ):
                raise InvalidMutation("Approved execution conditions differ from actual sources")
            command = await session.scalar(
                select(TaskCommand).where(
                    TaskCommand.tenant_id == task.tenant_id,
                    TaskCommand.command_id == outcome.command_id,
                )
            )
            receipt = await session.scalar(
                select(CommandReceipt)
                .where(
                    CommandReceipt.tenant_id == task.tenant_id,
                    CommandReceipt.command_id == outcome.command_id,
                    CommandReceipt.phase == "completed",
                )
                .order_by(CommandReceipt.receipt_sequence.desc())
                .limit(1)
            )
            if (
                command is None
                or receipt is None
                or (
                    command.task_id,
                    command.command_type,
                    command.actor_id,
                    command.target_approval_round,
                )
                != (task.id, "approval_decide", outcome.decided_by, frame.round)
                or (receipt.run_id, receipt.result_code, receipt.phase)
                != (ref.child_run_id, outcome.decision, "completed")
                or (command.organization_id, command.workspace_id)
                != (task.organization_id, task.workspace_id)
                or command.expires_at <= outcome.decided_at
                or command.payload.get("approval_id") != str(ref.approval_id)
                or command.payload.get("subject_digest") != ref.subject_digest
                or command.payload.get("decision") != outcome.decision
                or (command.payload.get("conditions") or None)
                != (conditions.model_dump(exclude_none=True) if conditions else None)
            ):
                raise InvalidMutation(
                    "Approved execution requires the actual completed human command receipt"
                )
            await self.subjects._execution(session, task, frame)
            plan, checked = await self.subjects._sources(
                session,
                task,
                frame,
                document,
                None,
                source_proof=_ApprovedSourceProof(request, binding, verify),
            )
            await self.subjects._authorize(
                session, task, ref.approval_id, escalated=ref.escalation_origin is not None
            )
            await self.subjects._execution(session, task, frame)
            await verify(binding)
            current_task = await session.scalar(
                select(Task)
                .where(Task.tenant_id == c.scope.tenant_id, Task.id == c.owner_id)
                .execution_options(populate_existing=True)
            )
            if current_task is None or original_task != (
                current_task.tenant_id,
                current_task.id,
                current_task.organization_id,
                current_task.workspace_id,
                current_task.employee_release_id,
                current_task.input_digest,
                current_task.risk_level,
                payload_checksum(current_task.input_manifest),
                current_task.requester_principal_id,
                current_task.owner_principal_id,
            ):
                raise InvalidMutation("Approved Task changed during captured source revalidation")
            if datetime.now(UTC) >= ref.deadline:
                raise InvalidMutation("Approved execution automatic credit expired")
            return plan, checked, binding
