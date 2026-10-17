"""Read the actual negative winner and completed command, never infer an approval."""

from gridcrew_application import InvalidMutation, ResourceNotFound
from gridcrew_application.agent_review_feedback import review_reason_checksum
from gridcrew_contracts.task_agent_approval_round import agent_approval_workflow_input
from gridcrew_contracts.task_agent_review_values import TaskAgentReviewInputSchema
from gridcrew_contracts.task_commands import ApprovalWorkflowOutcome
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.approval_facts import _outcome_from_decision
from gridcrew_persistence.models import (
    Approval,
    ApprovalDecision,
    ApprovalRound,
    CommandReceipt,
    Task,
    TaskCommand,
)
from gridcrew_persistence.task_agent_approval_documents import load_approval_document


async def read_review_command(
    session: AsyncSession, task: Task, schema: TaskAgentReviewInputSchema
) -> tuple[str, ApprovalWorkflowOutcome]:
    s, ref = schema, schema.origin
    document, stored = await load_approval_document(session, task, ref.preparation_operation_id)
    frame = agent_approval_workflow_input(document, stored)
    approval = await session.scalar(
        select(Approval)
        .where(Approval.tenant_id == task.tenant_id, Approval.id == frame.approval_id)
        .execution_options(populate_existing=True)
    )
    if approval is None or (approval.task_id, approval.approval_type) != (task.id, "agent_plan"):
        raise InvalidMutation("Review input belongs to another approval or Task")
    if (s.scope, s.task_id, s.release, s.baseline_input_digest, s.input_revision) != (
        document.subject.scope,
        task.id,
        document.subject.release,
        frame.input_digest,
        document.subject.input_revision,
    ) or (
        ref.approval_id,
        ref.approval_round,
        ref.subject_digest,
        ref.preparation_checksum,
        ref.plan_checksum,
        ref.parent,
        ref.child_workflow_id,
        ref.original_deadline,
    ) != (
        frame.approval_id,
        frame.round,
        frame.subject_digest,
        stored.document_checksum,
        document.subject.plan_checksum,
        frame.parent,
        frame.child_workflow_id,
        document.request.decision.inputs.deadline,
    ):
        raise InvalidMutation("Review input differs from its exact protected subject")
    row = await session.scalar(
        select(ApprovalRound)
        .where(
            ApprovalRound.tenant_id == task.tenant_id,
            ApprovalRound.approval_id == frame.approval_id,
            ApprovalRound.round == frame.round,
        )
        .execution_options(populate_existing=True)
    )
    decision = await session.scalar(
        select(ApprovalDecision)
        .where(
            ApprovalDecision.tenant_id == task.tenant_id,
            ApprovalDecision.approval_id == frame.approval_id,
            ApprovalDecision.round == frame.round,
        )
        .execution_options(populate_existing=True)
    )
    command = await session.scalar(
        select(TaskCommand)
        .where(TaskCommand.tenant_id == task.tenant_id, TaskCommand.command_id == ref.command_id)
        .execution_options(populate_existing=True)
    )
    receipt = await session.scalar(
        select(CommandReceipt)
        .where(
            CommandReceipt.tenant_id == task.tenant_id,
            CommandReceipt.command_id == ref.command_id,
            CommandReceipt.phase == "completed",
        )
        .order_by(CommandReceipt.receipt_sequence.desc())
        .limit(1)
        .execution_options(populate_existing=True)
    )
    if row is None or decision is None or command is None or receipt is None:
        raise ResourceNotFound("Actual review winner, command or completed receipt is unavailable")
    outcome = _outcome_from_decision(row, decision)
    if (
        (
            row.tenant_id,
            row.approval_id,
            row.round,
            row.child_workflow_id,
            row.child_run_id,
            row.subject_digest,
            row.target_action,
            row.input_revision_id,
            row.risk_level,
            row.approver_principal_id,
            row.escalation_principal_id,
            row.deadline_at,
            row.status_view,
        )
        != (
            task.tenant_id,
            frame.approval_id,
            frame.round,
            frame.child_workflow_id,
            ref.child_run_id,
            frame.subject_digest,
            frame.target_action,
            frame.input_revision_id,
            frame.risk_level,
            frame.approver_principal_id,
            frame.escalation_principal_id,
            frame.deadline_at,
            "changes_requested",
        )
        or outcome.decision != "changes_requested"
        or outcome.conditions is not None
        or outcome.decided_by != frame.approver_principal_id
        or outcome.command_id != ref.command_id
        or not ref.paused_at <= outcome.decided_at <= ref.resumed_at < frame.deadline_at
        or payload_checksum(outcome.model_dump(mode="json")) != ref.outcome_checksum
        or decision.authorization_result.get("allowed") is not True
        or decision.authorization_result.get("subject_digest") != frame.subject_digest
        or not decision.policy_versions
        or (
            command.task_id,
            command.command_type,
            command.actor_id,
            command.target_approval_round,
            command.organization_id,
            command.workspace_id,
        )
        != (
            task.id,
            "approval_decide",
            outcome.decided_by,
            frame.round,
            task.organization_id,
            task.workspace_id,
        )
        or command.expires_at <= outcome.decided_at
        or command.payload.get("approval_id") != str(frame.approval_id)
        or command.payload.get("subject_digest") != frame.subject_digest
        or command.payload.get("decision") != "changes_requested"
        or command.payload.get("conditions") not in (None, {})
        or (receipt.run_id, receipt.result_code, receipt.run_generation)
        != (ref.child_run_id, "changes_requested", ref.parent.run_generation)
    ):
        raise InvalidMutation("Review input requires its actual completed negative human command")
    reason = command.payload.get("reason")
    if not isinstance(reason, str) or review_reason_checksum(reason) != ref.reason_checksum:
        raise InvalidMutation("Review feedback differs from the actual human command reason")
    return reason, outcome
