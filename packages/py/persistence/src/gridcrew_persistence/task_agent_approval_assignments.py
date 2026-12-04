"""Resolve the fixed independent assignment, never a model-selected or free-form human."""

from uuid import UUID

from gridcrew_application import InvalidMutation
from gridcrew_contracts.task_agent_inputs import TaskAgentInputManifest


def approval_assignment(
    manifest: TaskAgentInputManifest, *, escalated: bool
) -> tuple[UUID, UUID, UUID | None]:
    approver = manifest.escalation_principal_id if escalated else manifest.approver_principal_id
    if approver is None:
        raise InvalidMutation("The original Task has no fixed independent approval assignment")
    return (
        manifest.execution_principal_id,
        approver,
        None if escalated else manifest.escalation_principal_id,
    )
