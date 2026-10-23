"""Current-rights port and negative-only observation of historical human decisions."""

from datetime import UTC, datetime
from typing import Protocol
from uuid import uuid5

from gridcrew_contracts.evaluation_approval_authorizations import (
    HistoricalApprovalAuthorizationSources,
    HistoricalApprovalRound,
)
from gridcrew_contracts.evaluation_native import EvaluationCaseNativeSources, NativeStepFact
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application import AuthorizationSubject, InvalidMutation
from gridcrew_application.authorization_capture import authorization_evaluator_checksum


class EvaluationApprovalAuthorizationReader(Protocol):
    async def read(
        self, subject: AuthorizationSubject, source: EvaluationCaseNativeSources
    ) -> HistoricalApprovalAuthorizationSources: ...


def approval_native_source_checksum(source: EvaluationCaseNativeSources) -> str:
    body = source.model_dump(mode="json", exclude={"approval_authorizations"})
    for run in body["runs"]:
        run.pop("observed_at", None)
    return payload_checksum(body)


def parent_references_approval(
    source: EvaluationCaseNativeSources, row: HistoricalApprovalRound
) -> bool:
    """Only an actual original parent Activity can corroborate the applied outcome."""
    outcome = row.outcome
    if outcome is None or outcome.decision not in {"approved", "conditionally_approved"}:
        return False
    if row.outcome_checksum != payload_checksum(outcome.model_dump(mode="json")):
        raise InvalidMutation("Historical human outcome checksum differs")
    for run in source.runs:
        for activity in run.activities:
            fact = activity.fact
            if not isinstance(fact, NativeStepFact) or fact.request.approval is None:
                continue
            ref, c = fact.request.approval, fact.request.decision.inputs.context
            if (
                c.owner_id,
                c.scope.tenant_id,
                c.scope.organization_id,
                c.scope.workspace_id,
                c.run_generation,
                c.actor_principal_id,
                c.release.checksum,
            ) == (
                source.task_id,
                run.target.tenant_id,
                run.target.organization_id,
                run.target.workspace_id,
                run.target.run_generation,
                run.target.execution_principal_id,
                run.target.release_checksum,
            ) and (
                ref.approval_id,
                ref.round,
                ref.subject_digest,
                ref.child_workflow_id,
                ref.child_run_id,
                ref.outcome_checksum,
            ) == (
                row.approval_id,
                row.round,
                row.subject_digest,
                row.child_workflow_id,
                row.child_run_id,
                row.outcome_checksum,
            ):
                return True
    return False


def approval_authorization_violation(source: EvaluationCaseNativeSources) -> bool:
    from gridcrew_application.historical_approval_authorization import (
        original_approval_authorization_verifier_checksum,
    )

    inventory = source.approval_authorizations
    if inventory is None:
        return False
    inventory = HistoricalApprovalAuthorizationSources.model_validate(inventory.model_dump())
    pin = original_approval_authorization_verifier_checksum()
    if (
        inventory.task_id != source.task_id
        or inventory.native_source_checksum != approval_native_source_checksum(source)
        or inventory.verifier_checksum != pin
    ):
        raise InvalidMutation("Approval inventory differs from the original case or verifier")
    commands = {c.command_id: c for c in inventory.commands}
    if len(commands) != len(inventory.commands):
        raise InvalidMutation("Approval inventory duplicates a command")
    evidence_ids = set()
    violation = False
    for row in inventory.rounds:
        bound = parent_references_approval(source, row)
        if (row.native_decision_binding == "parent_execution_reference") != bound:
            raise InvalidMutation("Approval native association differs from the actual parent")
        if row.outcome is None:
            continue
        command = commands.get(row.outcome.command_id)
        if command is None or (command.approval_id, command.round) != (row.approval_id, row.round):
            raise InvalidMutation("Approval outcome has no original command")
        authorization = command.authorization
        if authorization is None:
            continue
        if (
            authorization.command_id != command.command_id
            or authorization.evidence_id != uuid5(command.command_id, "decision-authorization")
            or authorization.command_checksum != command.command_checksum
            or authorization.outcome_checksum != row.outcome_checksum
            or authorization.evidence_id in evidence_ids
            or authorization.verifier_checksum != pin
            or not row.outcome.decided_at <= authorization.confirmed_at <= datetime.now(UTC)
            or (authorization.verification == "original_checks_replayed")
            != (authorization.evaluator_checksum == authorization_evaluator_checksum())
            or authorization.replayed_check_count
            != (
                authorization.check_count
                if authorization.verification == "original_checks_replayed"
                else 0
            )
        ):
            raise InvalidMutation("Approval authorization differs from its original decision")
        evidence_ids.add(authorization.evidence_id)
        # A denied admission or Temporal timer is not an unauthorized human decision.
        # No native association means the SQL observation alone cannot fail the case.
        violation |= bool(
            bound and command.command_type == "approval_decide" and authorization.violations
        )
    return violation
