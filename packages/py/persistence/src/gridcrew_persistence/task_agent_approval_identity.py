"""Stable original approval identities, independent of producer composition."""

from uuid import NAMESPACE_URL, UUID, uuid5

from gridcrew_contracts.task_agent_approval import TaskAgentApprovalOpenRequest

NAMESPACE = uuid5(NAMESPACE_URL, "gridcrew/task-agent/approval-preparation/v1")
OPERATION = "task_agent_approval_prepare"


def task_agent_approval_id(request: TaskAgentApprovalOpenRequest) -> UUID:
    candidate = request.decision.cognition.decision
    assert candidate is not None
    return uuid5(
        NAMESPACE,
        f"{request.decision.tenant_id}:{request.decision.task_id}:{candidate.evidence_id}",
    )


def task_agent_approval_operation_id(request: TaskAgentApprovalOpenRequest) -> UUID:
    return uuid5(task_agent_approval_id(request), f"round:{request.round}")
