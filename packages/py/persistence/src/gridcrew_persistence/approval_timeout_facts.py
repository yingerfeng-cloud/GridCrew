"""Re-read the original kernel's negative timeout fact; it never grants approval."""

from gridcrew_application import InvalidMutation, ResourceNotFound
from gridcrew_contracts.task_agent_approval_round import TaskAgentApprovalWorkflowInput
from gridcrew_contracts.task_commands import ApprovalWorkflowOutcome
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.approval_facts import _outcome_from_decision, approval_timeout_command_id
from gridcrew_persistence.models import (
    Approval,
    ApprovalDecision,
    ApprovalRound,
    CommandReceipt,
    Task,
    TaskCommand,
)


async def read_approval_timeout(
    session: AsyncSession, task: Task, source: TaskAgentApprovalWorkflowInput, child_run_id: str
) -> ApprovalWorkflowOutcome:
    approval = await session.scalar(
        select(Approval)
        .where(Approval.tenant_id == task.tenant_id, Approval.id == source.approval_id)
        .execution_options(populate_existing=True)
    )
    row = await session.scalar(
        select(ApprovalRound)
        .where(
            ApprovalRound.tenant_id == task.tenant_id,
            ApprovalRound.approval_id == source.approval_id,
            ApprovalRound.round == 1,
        )
        .execution_options(populate_existing=True)
    )
    decision = await session.scalar(
        select(ApprovalDecision)
        .where(
            ApprovalDecision.tenant_id == task.tenant_id,
            ApprovalDecision.approval_id == source.approval_id,
            ApprovalDecision.round == 1,
        )
        .execution_options(populate_existing=True)
    )
    identity = approval_timeout_command_id(task.tenant_id, source.approval_id, 1)
    command = await session.scalar(
        select(TaskCommand)
        .where(TaskCommand.tenant_id == task.tenant_id, TaskCommand.command_id == identity)
        .execution_options(populate_existing=True)
    )
    receipt = await session.scalar(
        select(CommandReceipt)
        .where(
            CommandReceipt.tenant_id == task.tenant_id,
            CommandReceipt.command_id == identity,
            CommandReceipt.phase == "completed",
        )
        .order_by(CommandReceipt.receipt_sequence.desc())
        .limit(1)
        .execution_options(populate_existing=True)
    )
    if approval is None or row is None or decision is None or command is None or receipt is None:
        raise ResourceNotFound("Original human timeout facts are unavailable")
    outcome = _outcome_from_decision(row, decision)
    payload = {
        "schema_version": 1,
        "source": "temporal_timer",
        "approval_id": str(source.approval_id),
        "round": 1,
        "subject_digest": source.subject_digest,
    }
    if (
        (approval.task_id, approval.approval_type) != (task.id, "agent_plan")
        or (
            row.tenant_id,
            row.approval_id,
            row.round,
            row.child_workflow_id,
            row.child_run_id,
            row.subject_digest,
            row.input_revision_id,
            row.target_action,
            row.risk_level,
            row.approver_principal_id,
            row.escalation_principal_id,
            row.deadline_at,
            row.status_view,
        )
        != (
            task.tenant_id,
            source.approval_id,
            1,
            source.child_workflow_id,
            child_run_id,
            source.subject_digest,
            source.input_revision_id,
            source.target_action,
            source.risk_level,
            source.approver_principal_id,
            source.escalation_principal_id,
            source.deadline_at,
            "timed_out",
        )
        or outcome.decision != "timed_out"
        or outcome.conditions is not None
        or outcome.command_id != identity
        or outcome.decided_at < source.deadline_at
        or decision.authorization_result != {"source": "temporal_timer", "allowed": False}
        or decision.policy_versions != ["m2:approval-timeout-v1"]
        or (
            command.task_id,
            command.command_type,
            command.target_approval_round,
            command.actor_id,
            command.organization_id,
            command.workspace_id,
            command.expires_at,
            command.payload,
            command.payload_hash,
        )
        != (
            task.id,
            "approval_timeout",
            1,
            outcome.decided_by,
            task.organization_id,
            task.workspace_id,
            source.deadline_at,
            payload,
            payload_checksum(payload),
        )
        or (receipt.phase, receipt.result_code, receipt.run_id, receipt.run_generation)
        != ("completed", "timed_out", child_run_id, source.parent.run_generation)
        or receipt.completed_at is None
        or receipt.completed_at < outcome.decided_at
    ):
        raise InvalidMutation("Escalation requires the actual original completed timer outcome")
    return outcome
