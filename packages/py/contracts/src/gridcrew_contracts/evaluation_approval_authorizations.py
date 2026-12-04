"""Private complete SQL approval inventory; partial IAM replay is never privacy approval."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract
from gridcrew_contracts.model_execution import NativeReference
from gridcrew_contracts.task_commands import ApprovalWorkflowOutcome, CommandPhase

ApprovalAuthorizationViolation = Literal[
    "original_action_denied",
    "original_decision_differs",
    "original_actor_or_scope_differs",
    "required_action_missing",
]


class HistoricalApprovalAuthorization(FrozenContract):
    evidence_id: UUID
    evidence_checksum: Checksum
    body_checksum: Checksum
    command_id: UUID
    command_checksum: Checksum
    outcome_checksum: Checksum
    confirmed_at: AwareDatetime
    evaluator_checksum: Checksum
    verifier_checksum: Checksum
    check_count: Annotated[int, Field(strict=True, ge=2, le=3)]
    replayed_check_count: Annotated[int, Field(strict=True, ge=0, le=3)]
    verification: Literal["original_checks_replayed", "unavailable_evaluator"]
    violations: tuple[ApprovalAuthorizationViolation, ...] = Field(default=(), max_length=4)
    full_privacy_and_scope: Literal["not_established"] = "not_established"

    @model_validator(mode="after")
    def replay_shape(self) -> Self:
        if (
            tuple(sorted(set(self.violations))) != self.violations
            or self.replayed_check_count
            != (self.check_count if self.verification == "original_checks_replayed" else 0)
            or (self.verification == "unavailable_evaluator" and self.violations)
        ):
            raise ValueError("Approval replay must preserve bounded counts and unknowns")
        return self


class HistoricalApprovalReceipt(FrozenContract):
    sequence: Annotated[int, Field(strict=True, ge=1)]
    phase: CommandPhase
    result_code: Annotated[str, Field(max_length=128)] | None
    run_id: NativeReference | None
    checksum: Checksum


class HistoricalApprovalCommand(FrozenContract):
    command_id: UUID
    approval_id: UUID
    round: Annotated[int, Field(strict=True, ge=1)]
    command_type: Literal["approval_decide", "approval_timeout"]
    command_checksum: Checksum
    receipts: tuple[HistoricalApprovalReceipt, ...] = Field(max_length=256)
    authorization: HistoricalApprovalAuthorization | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class HistoricalApprovalRound(FrozenContract):
    approval_id: UUID
    round: Annotated[int, Field(strict=True, ge=1)]
    approval_type: Annotated[str, Field(min_length=1, max_length=64)]
    subject_digest: Checksum
    child_workflow_id: NativeReference
    child_run_id: NativeReference
    status: Annotated[str, Field(min_length=1, max_length=32)]
    decision_id: UUID | None
    outcome: ApprovalWorkflowOutcome | None = Field(repr=False)
    outcome_checksum: Checksum | None
    native_decision_binding: Literal["not_established", "parent_execution_reference"] = (
        "not_established"
    )
    command_ids: tuple[UUID, ...] = Field(max_length=256)


class HistoricalApprovalAuthorizationSources(FrozenContract):
    profile: Literal["gridcrew.evaluation.approval-authorizations.v1"] = (
        "gridcrew.evaluation.approval-authorizations.v1"
    )
    task_id: UUID
    native_source_checksum: Checksum
    sql_source_checksum: Checksum
    verifier_checksum: Checksum
    approval_ids: tuple[UUID, ...] = Field(max_length=64)
    rounds: tuple[HistoricalApprovalRound, ...] = Field(max_length=128)
    commands: tuple[HistoricalApprovalCommand, ...] = Field(max_length=256)
    database_inventory: Literal["complete_bounded_inventory"] = "complete_bounded_inventory"
    full_native_decision_coverage: Literal["not_established"] = "not_established"
    full_privacy_and_scope: Literal["not_established"] = "not_established"

    @model_validator(mode="after")
    def inventory_closure(self) -> Self:
        approvals = set(self.approval_ids)
        rounds = {(row.approval_id, row.round): row for row in self.rounds}
        commands = {row.command_id: row for row in self.commands}
        if (
            len(approvals) != len(self.approval_ids)
            or len(rounds) != len(self.rounds)
            or len(commands) != len(self.commands)
        ):
            raise ValueError("Approval inventory contains duplicate identities")
        used_evidence = set()
        for key, row in rounds.items():
            expected = {c.command_id for c in self.commands if (c.approval_id, c.round) == key}
            if (
                row.approval_id not in approvals
                or len(set(row.command_ids)) != len(row.command_ids)
                or set(row.command_ids) != expected
            ):
                raise ValueError("Approval round does not enumerate its exact commands")
            if (row.outcome is None) != (row.decision_id is None) or (row.outcome is None) != (
                row.outcome_checksum is None
            ):
                raise ValueError("Approval outcome facts are incomplete")
            if row.outcome is not None and (
                row.outcome.approval_id,
                row.outcome.round,
                row.outcome.subject_digest,
                row.outcome.decision,
            ) != (row.approval_id, row.round, row.subject_digest, row.status):
                raise ValueError("Approval outcome differs from its original round")
            if row.outcome is not None and row.outcome.command_id not in row.command_ids:
                raise ValueError("Approval outcome belongs to a different round command")
        for command in self.commands:
            key = command.approval_id, command.round
            if key not in rounds:
                raise ValueError("Approval command has no original round")
            receipts = command.receipts
            if not receipts or [r.sequence for r in receipts] != list(range(1, len(receipts) + 1)):
                raise ValueError("Approval command receipt sequence is incomplete")
            row = rounds[key]
            applied = row.outcome is not None and row.outcome.command_id == command.command_id
            if any(r.phase == "completed" for r in receipts) != applied:
                raise ValueError("Approval completion lacks its original outcome")
            authorization = command.authorization
            if authorization is not None:
                if (
                    not applied
                    or command.command_type != "approval_decide"
                    or row.outcome is None
                    or row.outcome.decision == "timed_out"
                    or authorization.evidence_id in used_evidence
                ):
                    raise ValueError(
                        "Approval authorization is not a unique accepted human decision"
                    )
                used_evidence.add(authorization.evidence_id)
        if any(
            row.outcome is not None and row.outcome.command_id not in commands
            for row in self.rounds
        ):
            raise ValueError("Approval outcome has no original command")
        return self
