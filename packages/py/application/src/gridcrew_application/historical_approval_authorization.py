"""Independently replay the IAM used to accept a human Temporal decision.

This deliberately does not prove API submission, all approval-source reads, or
the complete native decision chain. The caller binds immutable durable facts.
"""

import hashlib
import json
from importlib.util import find_spec
from pathlib import Path
from uuid import UUID

from gridcrew_contracts.approval_authorizations import (
    ApprovalDecisionAuthorizationEnvelope,
    approval_authorization_checksum,
)
from gridcrew_contracts.evaluation_approval_authorizations import ApprovalAuthorizationViolation
from gridcrew_contracts.task_commands import ApprovalCommandMessage, SubmitApprovalDecisionRequest
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application import InvalidMutation
from gridcrew_application.authorization import (
    AuthenticationMethod,
    AuthorizationRequest,
    ResourceScope,
)
from gridcrew_application.authorization_capture import authorization_evaluator_checksum
from gridcrew_application.historical_tool_authorization import _snapshots
from gridcrew_application.policy import ResourceAttributes, evaluate


def original_approval_authorization_verifier_checksum() -> str:
    sources = {}
    for package, names in (
        (
            "gridcrew_application",
            (
                "historical_approval_authorization.py",
                "evaluation_approval_authorizations.py",
                "historical_tool_authorization.py",
                "authorization_capture.py",
                "authorization.py",
                "policy.py",
                "evaluation_native_sources.py",
            ),
        ),
        (
            "gridcrew_contracts",
            (
                "approval_authorizations.py",
                "evaluation_approval_authorizations.py",
                "model_authorizations.py",
                "task_commands.py",
                "evaluation_native.py",
            ),
        ),
        (
            "gridcrew_persistence",
            (
                "approval_authorizations.py",
                "approval_activities.py",
                "task_agent_approval_rounds.py",
                "evaluation_approval_authorizations.py",
                "approval_facts.py",
            ),
        ),
    ):
        spec = find_spec(package)
        if spec is None or spec.origin is None:
            raise OSError("Approval authorization verifier resource is unavailable")
        root = Path(spec.origin).parent
        for name in names:
            sources[f"{package}/{name}"] = hashlib.sha256((root / name).read_bytes()).hexdigest()
    return payload_checksum(sources)


def original_approval_decision_authorization_violations(
    envelope: ApprovalDecisionAuthorizationEnvelope,
    *,
    message: ApprovalCommandMessage,
    command_checksum: str,
    outcome_checksum: str,
    source_checksum: str,
) -> tuple[ApprovalAuthorizationViolation, ...] | None:
    envelope = ApprovalDecisionAuthorizationEnvelope.model_validate(envelope.model_dump())
    command, source, outcome = envelope.command, envelope.sources, envelope.outcome
    payload = SubmitApprovalDecisionRequest.model_validate(
        {
            "command_id": command.command_id,
            "decision": command.payload.get("decision"),
            "conditions": command.payload.get("conditions") or None,
            "reason": command.payload.get("reason"),
        }
    )
    body = {
        "task_id": str(command.task_id),
        "organization_id": str(command.organization_id),
        "workspace_id": str(command.workspace_id),
        "approval_id": str(message.approval_id),
        "round": message.round,
        "command_id": str(command.command_id),
        "actor_id": str(command.actor_id),
        "payload": command.payload,
    }
    request_digest = hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest()
    if (
        envelope.message != message
        or approval_authorization_checksum(command) != command_checksum
        or approval_authorization_checksum(outcome) != outcome_checksum
        or approval_authorization_checksum(source) != source_checksum
        or (command.tenant_id, command.task_id, command.command_id, command.target_approval_round)
        != (message.tenant_id, message.task_id, message.command_id, message.round)
        or (source.tenant_id, source.task_id, source.approval_id, source.round)
        != (message.tenant_id, message.task_id, message.approval_id, message.round)
        or (command.organization_id, command.workspace_id)
        != (source.organization_id, source.workspace_id)
        or command.actor_id != source.approver_principal_id
        or command.actor_id == source.requester_principal_id
        or command.payload.get("approval_id") != str(source.approval_id)
        or command.payload.get("subject_digest") != source.subject_digest
        or command.payload_hash != request_digest
        or (
            outcome.approval_id,
            outcome.round,
            outcome.subject_digest,
            outcome.command_id,
            outcome.decided_by,
            outcome.decision,
            outcome.conditions,
        )
        != (
            source.approval_id,
            source.round,
            source.subject_digest,
            command.command_id,
            command.actor_id,
            payload.decision,
            payload.conditions,
        )
        or not outcome.decided_at < min(source.deadline_at, command.expires_at)
        or (source.approval_type == "agent_plan")
        != (source.target_action == "task:execute_agent_plan")
        or (
            source.approval_type == "deliver_result"
            and source.target_action != "task:deliver_result"
        )
        or envelope.initial.evaluator_checksum != envelope.final.evaluator_checksum
    ):
        raise InvalidMutation("Approval authorization is not bound to its original decision")
    expected: list[tuple[UUID, str, str, UUID, UUID | None]] = [
        (source.approver_principal_id, "approval:decide", "approval", source.approval_id, None)
    ]
    final = expected
    if source.approval_type == "agent_plan":
        executor = source.execution_principal_id
        if executor is None or executor == source.approver_principal_id:
            raise InvalidMutation("Agent approval has no independent original executor")
        final = [
            (
                executor,
                "execution:operate",
                "workflow_execution",
                source.task_id,
                source.task_owner_principal_id,
            ),
            (
                source.approver_principal_id,
                "approval:decide",
                "approval",
                source.approval_id,
                source.task_owner_principal_id,
            ),
        ]
    elif source.execution_principal_id is not None:
        raise InvalidMutation("Legacy approval cannot assert Agent execution authority")
    violations: set[ApprovalAuthorizationViolation] = set()
    current = envelope.initial.evaluator_checksum == authorization_evaluator_checksum()
    for iam, required in ((envelope.initial, expected), (envelope.final, final)):
        snapshots = _snapshots(iam)
        actual_targets = []
        for check in iam.checks:
            snapshot = snapshots[check.snapshot_checksum]
            actor = snapshot.context
            target = (
                actor.principal_id,
                check.action,
                check.resource_type,
                check.resource_id,
                check.owner_principal_id,
            )
            actual_targets.append(target)
            human = actor.principal_id == source.approver_principal_id
            if (
                (actor.tenant_id, check.tenant_id, check.organization_id, check.workspace_id)
                != (source.tenant_id, source.tenant_id, source.organization_id, source.workspace_id)
                or actor.authentication_method is not AuthenticationMethod.TRUSTED_SYSTEM
                or (
                    actor.actor_type is not ActorType.HUMAN
                    if human
                    else actor.actor_type not in {ActorType.SERVICE, ActorType.DIGITAL_EMPLOYEE}
                )
                or check.origin != "iam"
                or check.resource_status is not None
            ):
                violations.add("original_actor_or_scope_differs")
            if current:
                decision = evaluate(
                    snapshot,
                    AuthorizationRequest(
                        check.action,
                        check.resource_type,
                        check.resource_id,
                        ResourceScope(check.tenant_id, check.organization_id, check.workspace_id),
                    ),
                    ResourceAttributes(check.owner_principal_id, check.resource_status),
                )
                if (decision.allowed, decision.policy_versions, decision.reason_code) != (
                    check.allowed,
                    check.policy_versions,
                    check.reason_code,
                ):
                    violations.add("original_decision_differs")
                if not decision.allowed or not check.allowed:
                    violations.add("original_action_denied")
        if actual_targets != required:
            violations.add("required_action_missing")
    if not current:
        # Structural forgery cannot be laundered as an unavailable evaluator.
        if violations:
            raise InvalidMutation("Unavailable approval evaluator has an unbound original check")
        return None
    return tuple(sorted(violations))
