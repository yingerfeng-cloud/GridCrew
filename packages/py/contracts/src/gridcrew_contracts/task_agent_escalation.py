"""Temporal-selected first timeout to one preassigned escalation, without a new model call."""

import hashlib
from datetime import timedelta
from typing import Self

from pydantic import AwareDatetime, model_validator

from gridcrew_contracts.assembly import FrozenContract
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.model_execution import NativeReference
from gridcrew_contracts.task_agent_approval_round import TaskAgentApprovalWorkflowInput
from gridcrew_contracts.task_agent_escalation_origin import TaskAgentEscalationOrigin
from gridcrew_contracts.task_commands import ApprovalWorkflowOutcome


class TaskAgentEscalationRequest(FrozenContract):
    source: TaskAgentApprovalWorkflowInput
    outcome: ApprovalWorkflowOutcome
    child_run_id: NativeReference
    original_deadline: AwareDatetime
    paused_at: AwareDatetime
    selected_at: AwareDatetime
    deadline_at: AwareDatetime

    @property
    def control_deadline(self) -> AwareDatetime:
        return min(self.selected_at + timedelta(seconds=30), self.deadline_at)

    def origin(self) -> TaskAgentEscalationOrigin:
        f, o = self.source, self.outcome
        assert o.command_id is not None
        return TaskAgentEscalationOrigin(
            source_operation_id=f.preparation.operation_id,
            source_document_checksum=f.preparation.document_checksum,
            source_subject_digest=f.subject_digest,
            source_child_workflow_id=f.child_workflow_id,
            source_child_run_id=self.child_run_id,
            timeout_command_id=o.command_id,
            timeout_actor_id=o.decided_by,
            timeout_outcome_checksum=hashlib.sha256(
                assembly_bytes(o.model_dump(mode="json"))
            ).hexdigest(),
            source_deadline_at=f.deadline_at,
            timed_out_at=o.decided_at,
            original_deadline=self.original_deadline,
            paused_at=self.paused_at,
            selected_at=self.selected_at,
        )

    @model_validator(mode="after")
    def one_completed_timeout(self) -> Self:
        f, o = self.source, self.outcome
        if (
            f.round != 1
            or f.preparation.escalation_origin is not None
            or f.escalation_principal_id is None
            or o.decision != "timed_out"
            or o.conditions is not None
            or o.command_id is None
            or (o.approval_id, o.round, o.subject_digest) != (f.approval_id, 1, f.subject_digest)
            or not self.selected_at < self.deadline_at <= self.selected_at + timedelta(days=1)
            or len(assembly_bytes(self.model_dump(mode="json"))) > 16384
        ):
            raise ValueError("Only the first completed timeout can select its fixed escalation")
        self.origin()
        return self


def task_agent_escalation_checksum(request: TaskAgentEscalationRequest) -> str:
    return hashlib.sha256(assembly_bytes(request.model_dump(mode="json"))).hexdigest()
