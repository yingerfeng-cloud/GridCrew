"""Typed Agent subjects for the existing human approval Workflow, without file aliases."""

import hashlib
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract, non_nil_uuid
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.model_execution import ModelExecutionBinding, NativeReference
from gridcrew_contracts.task_agent_approval import (
    Risk,
    TaskAgentApprovalDocument,
    TaskAgentApprovalOpenRequest,
    TaskAgentApprovalReference,
    task_agent_approval_subject_checksum,
)
from gridcrew_contracts.task_commands import ApprovalWorkflowInput

type ApprovalRoundPhase = Literal["begin", "decide", "timeout"]


class TaskAgentApprovalWorkflowInput(FrozenContract):
    profile: Literal["gridcrew.task.agent.approval-workflow.v1"] = (
        "gridcrew.task.agent.approval-workflow.v1"
    )
    tenant_id: UUID
    task_id: UUID
    approval_id: UUID
    round: Annotated[int, Field(strict=True, ge=1, le=6)]
    subject_digest: Checksum
    input_digest: Checksum
    input_revision_id: UUID | None = None
    target_action: Literal["task:execute_agent_plan"] = "task:execute_agent_plan"
    risk_level: Risk
    execution_principal_id: UUID
    approver_principal_id: UUID
    escalation_principal_id: UUID | None = None
    deadline_at: AwareDatetime
    correlation_id: NativeReference
    trace_id: NativeReference
    parent: ModelExecutionBinding
    preparation: TaskAgentApprovalReference

    @model_validator(mode="after")
    def exact_reference(self) -> Self:
        identities = [self.execution_principal_id, self.approver_principal_id]
        if self.escalation_principal_id is not None:
            identities.append(self.escalation_principal_id)
        for identity in (self.tenant_id, self.task_id, self.approval_id, *identities):
            non_nil_uuid(identity, "approval_identity")
        if self.input_revision_id is not None:
            non_nil_uuid(self.input_revision_id, "input_revision_id")
        if (
            len(set(identities)) != len(identities)
            or (
                self.approval_id,
                self.round,
                self.subject_digest,
                self.deadline_at,
            )
            != (
                self.preparation.approval_id,
                self.preparation.round,
                self.preparation.subject_checksum,
                self.preparation.deadline_at,
            )
            or (
                self.parent != self.preparation.parent
                or self.risk_level != self.preparation.risk_level
                or self.input_revision_id != self.preparation.input_revision_id
            )
        ):
            raise ValueError("Approval child must preserve its exact independent subject reference")
        if len(assembly_bytes(self.model_dump(mode="json"))) > 8192:
            raise ValueError("Approval child exceeds its reference-only frame limit")
        return self

    @property
    def child_workflow_id(self) -> str:
        return f"gc-agent-approval-v1-{self.tenant_id.hex}-{self.approval_id.hex}-r{self.round}"


type HumanApprovalInput = ApprovalWorkflowInput | TaskAgentApprovalWorkflowInput


def agent_approval_workflow_input(
    document: TaskAgentApprovalDocument, reference: TaskAgentApprovalReference
) -> TaskAgentApprovalWorkflowInput:
    r, s = document.request, document.subject
    if (
        hashlib.sha256(assembly_bytes(document.model_dump(mode="json"))).hexdigest()
        != reference.document_checksum
        or task_agent_approval_subject_checksum(document, reference.approval_id)
        != reference.subject_checksum
    ):
        raise ValueError("Approval child reference differs from its actual protected document")
    return TaskAgentApprovalWorkflowInput(
        tenant_id=s.scope.tenant_id,
        task_id=s.task_id,
        approval_id=reference.approval_id,
        round=r.round,
        subject_digest=reference.subject_checksum,
        input_digest=s.input_digest,
        input_revision_id=s.input_revision_id,
        risk_level=s.risk_level,
        execution_principal_id=r.decision.inputs.context.actor_principal_id,
        approver_principal_id=r.approver_principal_id,
        escalation_principal_id=r.escalation_principal_id,
        deadline_at=r.deadline_at,
        correlation_id=r.correlation_id,
        trace_id=r.trace_id,
        parent=document.binding,
        preparation=reference,
    )


def agent_approval_child_input(
    opening: TaskAgentApprovalOpenRequest,
    reference: TaskAgentApprovalReference,
) -> TaskAgentApprovalWorkflowInput:
    """Build the small child frame from server-produced refs, without protected parameters."""
    c = opening.decision.inputs.context
    parent = reference.parent
    if (
        reference.risk_level is None
        or parent is None
        or (reference.round, reference.deadline_at) != (opening.round, opening.deadline_at)
        or parent.run_generation != c.run_generation
        or (c.input_revision == 1) != (reference.input_revision_id is None)
    ):
        raise ValueError("Approval child requires its current complete server-produced reference")
    assert parent is not None
    return TaskAgentApprovalWorkflowInput(
        tenant_id=c.scope.tenant_id,
        task_id=c.owner_id,
        approval_id=reference.approval_id,
        round=reference.round,
        subject_digest=reference.subject_checksum,
        input_digest=c.input_digest,
        input_revision_id=reference.input_revision_id,
        risk_level=reference.risk_level,
        execution_principal_id=c.actor_principal_id,
        approver_principal_id=opening.approver_principal_id,
        escalation_principal_id=opening.escalation_principal_id,
        deadline_at=reference.deadline_at,
        correlation_id=opening.correlation_id,
        trace_id=opening.trace_id,
        parent=parent,
        preparation=reference,
    )


def agent_approval_round_checksum(request: TaskAgentApprovalWorkflowInput) -> str:
    return hashlib.sha256(assembly_bytes(request.model_dump(mode="json"))).hexdigest()


class TaskAgentApprovalRoundAdmission(FrozenContract):
    request_checksum: Checksum
    child_workflow_id: NativeReference
    workflow_build_id: NativeReference
    run_generation: Annotated[int, Field(strict=True, ge=1)]
    deadline_at: AwareDatetime
    cancel_requested: Annotated[bool, Field(strict=True)]
