"""Read a persisted human outcome without loading approval writers or native adapters."""

from gridcrew_contracts.task_commands import ApprovalWorkflowOutcome

from gridcrew_persistence.models import ApprovalDecision, ApprovalRound


def _outcome_from_decision(
    round_record: ApprovalRound, decision: ApprovalDecision
) -> ApprovalWorkflowOutcome:
    return ApprovalWorkflowOutcome.model_validate(
        {
            "approval_id": round_record.approval_id,
            "round": round_record.round,
            "subject_digest": round_record.subject_digest,
            "decision": decision.decision,
            "command_id": decision.command_id,
            "decided_by": decision.decided_by,
            "conditions": decision.conditions or None,
            "decided_at": decision.decided_at,
        }
    )
