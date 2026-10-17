"""Completed negative human outcome to a bounded original Task input revision."""

import hashlib
from datetime import timedelta
from typing import Annotated, Self

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import FrozenContract
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.model_execution import NativeReference
from gridcrew_contracts.task_agent import TaskAgentBootstrap
from gridcrew_contracts.task_agent_approval_round import TaskAgentApprovalWorkflowInput
from gridcrew_contracts.task_agent_review_values import (
    TaskAgentReviewInputSchema,
    TaskAgentReviewInputValues,
    TaskAgentReviewOrigin,
)
from gridcrew_contracts.task_commands import ApprovalWorkflowOutcome, InputRevisionOutcome


class TaskAgentReviewRequest(FrozenContract):
    previous: TaskAgentBootstrap
    frame: TaskAgentApprovalWorkflowInput
    outcome: ApprovalWorkflowOutcome
    child_run_id: NativeReference
    paused_at: AwareDatetime
    resumed_at: AwareDatetime
    remaining_microseconds: Annotated[int, Field(strict=True, ge=1, le=300_000_000)]
    deadline: AwareDatetime

    @model_validator(mode="after")
    def exact_negative_outcome(self) -> Self:
        c, f, o = self.previous.inputs.context, self.frame, self.outcome
        if (
            (f.tenant_id, f.task_id, f.input_digest, f.execution_principal_id)
            != (c.scope.tenant_id, c.owner_id, c.input_digest, c.actor_principal_id)
            or f.parent.run_generation != c.run_generation
            or not 1 <= c.input_revision <= 6
            or o.decision != "changes_requested"
            or o.conditions is not None
            or (o.approval_id, o.round, o.subject_digest, o.decided_by)
            != (f.approval_id, f.round, f.subject_digest, f.approver_principal_id)
            or o.command_id is None
            or not self.paused_at <= o.decided_at <= self.resumed_at < f.deadline_at
            or self.remaining_microseconds
            != (self.previous.inputs.deadline - self.paused_at) // timedelta(microseconds=1)
            or self.deadline
            != self.resumed_at + timedelta(microseconds=self.remaining_microseconds)
            or len(assembly_bytes(self.model_dump(mode="json"))) > 24576
        ):
            raise ValueError("Review resumption requires its exact completed negative outcome")
        return self

    def origin(self, reason_checksum: str, plan_checksum: str) -> TaskAgentReviewOrigin:
        f, o = self.frame, self.outcome
        assert o.command_id is not None
        return TaskAgentReviewOrigin(
            approval_id=f.approval_id,
            approval_round=f.round,
            subject_digest=f.subject_digest,
            preparation_operation_id=f.preparation.operation_id,
            preparation_checksum=f.preparation.document_checksum,
            plan_checksum=plan_checksum,
            parent=f.parent,
            child_workflow_id=f.child_workflow_id,
            child_run_id=self.child_run_id,
            outcome_checksum=hashlib.sha256(assembly_bytes(o.model_dump(mode="json"))).hexdigest(),
            command_id=o.command_id,
            reason_checksum=reason_checksum,
            original_deadline=self.previous.inputs.deadline,
            paused_at=self.paused_at,
            resumed_at=self.resumed_at,
            remaining_microseconds=self.remaining_microseconds,
            deadline=self.deadline,
        )


def task_agent_review_checksum(request: TaskAgentReviewRequest) -> str:
    return hashlib.sha256(assembly_bytes(request.model_dump(mode="json"))).hexdigest()


class TaskAgentReviewDocument(FrozenContract):
    request: TaskAgentReviewRequest
    input_schema: TaskAgentReviewInputSchema
    values: TaskAgentReviewInputValues
    revision: InputRevisionOutcome

    @model_validator(mode="after")
    def exact_revision(self) -> Self:
        r, s, v, o = self.request, self.input_schema, self.values, self.revision
        c = r.previous.inputs.context
        if (
            (s.scope, s.task_id, s.release, s.baseline_input_digest, s.input_revision)
            != (c.scope, c.owner_id, c.release, c.input_digest, c.input_revision)
            or s.origin != r.origin(v.reason_checksum, s.origin.plan_checksum)
            or v.source_command_id != r.outcome.command_id
            or (o.request_id, o.revision_id, o.round, o.revision, o.submitted_by)
            != (s.request_id, s.revision_id, s.input_revision, 1, r.outcome.decided_by)
        ):
            raise ValueError("Review document differs from its exact original revision")
        return self
