"""Protected approval preparation facts and small refs; none authorize execution."""

import hashlib
from datetime import timedelta
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import (
    AssetScopeContract,
    AssetVersionContract,
    Checksum,
    FrozenContract,
    LogicalKey,
    PayloadReference,
    non_nil_uuid,
)
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.model_execution import ModelExecutionBinding, NativeReference
from gridcrew_contracts.task_agent import TaskAgentDecisionRequest
from gridcrew_contracts.task_agent_escalation_origin import TaskAgentEscalationOrigin

Risk = Literal["low", "medium", "high", "critical"]


class TaskAgentApprovalOpenRequest(FrozenContract):
    decision: TaskAgentDecisionRequest
    plan_checksum: Checksum
    round: Annotated[int, Field(strict=True, ge=1, le=6)]
    approver_principal_id: UUID
    escalation_principal_id: UUID | None = None
    deadline_at: AwareDatetime
    correlation_id: NativeReference
    trace_id: NativeReference

    @model_validator(mode="after")
    def independent_assignment(self) -> Self:
        non_nil_uuid(self.approver_principal_id, "approver_principal_id")
        ids = [self.approver_principal_id, self.decision.inputs.context.actor_principal_id]
        if self.escalation_principal_id is not None:
            non_nil_uuid(self.escalation_principal_id, "escalation_principal_id")
            ids.append(self.escalation_principal_id)
        if len(ids) != len(set(ids)) or self.decision.inputs.operation != "plan":
            raise ValueError("Approval preparation requires an independent assignment and plan")
        if len(assembly_bytes(self.model_dump(mode="json"))) > 16384:
            raise ValueError(
                "Approval preparation request exceeds its reference-only payload limit"
            )
        return self


def task_agent_approval_open_checksum(request: TaskAgentApprovalOpenRequest) -> str:
    return hashlib.sha256(assembly_bytes(request.model_dump(mode="json"))).hexdigest()


class TaskAgentApprovalPreviewReference(FrozenContract):
    """A real read-only preview must be independently checked by its server producer."""

    operation_id: UUID
    tool: AssetVersionContract
    connector: AssetVersionContract
    environment: AssetVersionContract
    target: PayloadReference
    parameters: PayloadReference
    parameters_checksum: Checksum
    evidence_id: UUID
    evidence_checksum: Checksum
    observed_at: AwareDatetime
    expires_at: AwareDatetime

    @model_validator(mode="after")
    def exact_preview(self) -> Self:
        non_nil_uuid(self.operation_id, "operation_id")
        non_nil_uuid(self.evidence_id, "evidence_id")
        if (
            (self.tool.kind, self.connector.kind, self.environment.kind)
            != ("tool", "connector", "connector_environment")
            or len({r.scope.tenant_id for r in (self.tool, self.connector, self.environment)}) != 1
            or self.observed_at >= self.expires_at
        ):
            raise ValueError("Preview requires exact governed versions and a bounded validity")
        return self


class TaskAgentApprovalStep(FrozenContract):
    step_key: LogicalKey
    capability: AssetVersionContract
    binding_id: LogicalKey
    implementation_checksum: Checksum
    input_schema_checksum: Checksum
    output_schema_checksum: Checksum
    parameters_checksum: Checksum
    governance_checksum: Checksum
    effect: Literal["read", "draft", "write"]
    risk_level: Risk
    tool_operations: Annotated[int, Field(strict=True, ge=0, le=4)]
    preview: TaskAgentApprovalPreviewReference | None = None

    @model_validator(mode="after")
    def no_unpreviewed_write(self) -> Self:
        if self.capability.kind not in {"skill", "tool"}:
            raise ValueError("Approval step requires a real Skill or Tool version")
        if self.effect == "write" and (
            self.preview is None or self.risk_level not in {"high", "critical"}
        ):
            raise ValueError("Write approval requires its real preview and server risk")
        if self.preview is not None and (
            self.effect != "write"
            or self.preview.parameters_checksum != self.parameters_checksum
            or self.preview.tool.scope.tenant_id != self.capability.scope.tenant_id
        ):
            raise ValueError("Preview differs from the approved exact parameters or scope")
        return self


class TaskAgentApprovalSubject(FrozenContract):
    profile: Literal["gridcrew.task.agent.approval-subject.v1"] = (
        "gridcrew.task.agent.approval-subject.v1"
    )
    scope: AssetScopeContract
    task_id: UUID
    release: AssetVersionContract
    input_revision: Annotated[int, Field(strict=True, ge=1, le=7)]
    input_digest: Checksum
    input_revision_id: UUID | None = None
    plan_checksum: Checksum
    task_risk_level: Risk
    risk_level: Risk
    sources: tuple[PayloadReference, ...] = Field(min_length=1, max_length=32)
    steps: tuple[TaskAgentApprovalStep, ...] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def fixed_subject(self) -> Self:
        non_nil_uuid(self.task_id, "task_id")
        if self.input_revision_id is not None:
            non_nil_uuid(self.input_revision_id, "input_revision_id")
        ranks = {"low": 0, "medium": 1, "high": 2, "critical": 3}
        if (
            (self.input_revision == 1) != (self.input_revision_id is None)
            or self.release.kind != "employee_release"
            or self.release.scope.tenant_id != self.scope.tenant_id
            or len({s.step_key for s in self.steps}) != len(self.steps)
            or any(s.capability.scope.tenant_id != self.scope.tenant_id for s in self.steps)
            or any(
                s.capability.scope.organization_id not in {None, self.scope.organization_id}
                or s.capability.scope.workspace_id not in {None, self.scope.workspace_id}
                for s in self.steps
            )
            or len(set(self.sources)) != len(self.sources)
            or sum(s.tool_operations for s in self.steps) > 4
            or ranks[self.risk_level]
            != max(ranks[self.task_risk_level], *(ranks[s.risk_level] for s in self.steps))
        ):
            raise ValueError(
                "Approval subject must preserve exact Task, input, capability and risk facts"
            )
        return self


class TaskAgentApprovalParameters(FrozenContract):
    step_key: LogicalKey
    parameters_json: Annotated[str, Field(min_length=2, max_length=16384)]

    @model_validator(mode="after")
    def bounded_parameters(self) -> Self:
        value = decode_json(self.parameters_json, max_bytes=16384)
        if not isinstance(value, dict) or assembly_bytes(value).decode() != self.parameters_json:
            raise ValueError("Protected approval parameters require canonical bounded JSON")
        return self


class TaskAgentApprovalDocument(FrozenContract):
    profile: Literal["gridcrew.task.agent.approval-preparation.v1"] = (
        "gridcrew.task.agent.approval-preparation.v1"
    )
    request: TaskAgentApprovalOpenRequest
    subject: TaskAgentApprovalSubject
    parameters: tuple[TaskAgentApprovalParameters, ...] = Field(min_length=1, max_length=8)
    binding: ModelExecutionBinding
    prepared_at: AwareDatetime
    escalation_origin: TaskAgentEscalationOrigin | None = Field(
        default=None, exclude_if=lambda v: v is None
    )

    @model_validator(mode="after")
    def exact_original_preparation(self) -> Self:
        c, s, request = self.request.decision.inputs.context, self.subject, self.request
        values = {v.step_key: v for v in self.parameters}
        if (
            (s.scope, s.task_id, s.release, s.input_revision, s.input_digest, s.plan_checksum)
            != (
                c.scope,
                c.owner_id,
                c.release,
                c.input_revision,
                c.input_digest,
                request.plan_checksum,
            )
            or len(values) != len(self.parameters)
            or set(values) != {v.step_key for v in s.steps}
            or any(
                hashlib.sha256(values[v.step_key].parameters_json.encode()).hexdigest()
                != v.parameters_checksum
                for v in s.steps
            )
            or self.binding.run_generation != c.run_generation
            or s.sources != request.decision.inputs.input_references
            or self.prepared_at >= request.deadline_at
            or (
                self.escalation_origin is None
                and self.prepared_at >= request.decision.inputs.deadline
            )
            or len(assembly_bytes(self.model_dump(mode="json"))) > 262144
        ):
            raise ValueError(
                "Approval preparation cannot replace its source, parameters or native generation"
            )
        origin = self.escalation_origin
        if origin is not None and (
            request.round != 2
            or request.escalation_principal_id is not None
            or origin.original_deadline != request.decision.inputs.deadline
            or not origin.selected_at <= self.prepared_at < request.deadline_at
            or request.deadline_at > origin.selected_at + timedelta(days=1)
        ):
            raise ValueError("Escalated document must preserve its actual first timeout")
        return self


class TaskAgentApprovalReference(FrozenContract):
    profile: Literal["gridcrew.task.agent.approval-preparation-reference.v1"] = (
        "gridcrew.task.agent.approval-preparation-reference.v1"
    )
    operation_id: UUID
    approval_id: UUID
    document_checksum: Checksum
    subject_checksum: Checksum
    round: Annotated[int, Field(strict=True, ge=1, le=6)]
    deadline_at: AwareDatetime
    # Earlier preparation references omit this summary; omission remains unknown.
    risk_level: Risk | None = Field(default=None, exclude_if=lambda value: value is None)
    input_revision_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    parent: ModelExecutionBinding | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    escalation_origin: TaskAgentEscalationOrigin | None = Field(
        default=None, exclude_if=lambda v: v is None
    )

    @model_validator(mode="after")
    def exact_ids(self) -> Self:
        non_nil_uuid(self.operation_id, "operation_id")
        non_nil_uuid(self.approval_id, "approval_id")
        if self.input_revision_id is not None:
            non_nil_uuid(self.input_revision_id, "input_revision_id")
        return self


def task_agent_approval_subject_checksum(
    document: TaskAgentApprovalDocument, approval_id: UUID
) -> str:
    """Bind human assignment/round/deadline as well as exact protected subject facts."""
    non_nil_uuid(approval_id, "approval_id")
    r = document.request
    body = {
        "subject": document.subject.model_dump(mode="json"),
        "approval_id": str(approval_id),
        "round": r.round,
        "approver_principal_id": str(r.approver_principal_id),
        "escalation_principal_id": str(r.escalation_principal_id)
        if r.escalation_principal_id
        else None,
        "deadline_at": r.deadline_at.isoformat(),
    }
    if document.escalation_origin is not None:
        body["escalation_origin_checksum"] = hashlib.sha256(
            assembly_bytes(document.escalation_origin.model_dump(mode="json"))
        ).hexdigest()
    return hashlib.sha256(assembly_bytes(body)).hexdigest()
