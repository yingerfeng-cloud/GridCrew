"""Private IAM at Temporal human-decision acceptance, not API submission authority."""

import hashlib
import json
import re
from typing import Annotated, Literal, Self
from uuid import UUID, uuid5

from pydantic import AwareDatetime, BaseModel, Field, JsonValue, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.model_authorizations import ModelAuthorizationEnvelope
from gridcrew_contracts.task_commands import ApprovalCommandMessage, ApprovalWorkflowOutcome

APPROVAL_AUTHORIZATION_KIND = "approval_decision_authorization_v1"
Text = Annotated[str, Field(min_length=1, max_length=256)]
HumanDecision = Literal["approved", "rejected", "changes_requested", "conditionally_approved"]


class CapturedApprovalCommand(FrozenContract):
    tenant_id: UUID
    command_id: UUID
    task_id: UUID
    schema_version: Annotated[int, Field(strict=True, ge=1)]
    command_type: Literal["approval_decide"]
    target_input_round: None
    target_approval_round: Annotated[int, Field(strict=True, ge=1)]
    expected_task_version: Annotated[int, Field(strict=True, ge=1)]
    actor_id: UUID
    organization_id: UUID | None
    workspace_id: UUID | None
    payload: dict[str, JsonValue] = Field(repr=False)
    payload_hash: Checksum
    correlation_id: Text
    trace_id: Text
    expires_at: AwareDatetime


class ApprovalDecisionSources(FrozenContract):
    tenant_id: UUID
    task_id: UUID
    organization_id: UUID | None
    workspace_id: UUID | None
    task_owner_principal_id: UUID | None
    requester_principal_id: UUID
    execution_principal_id: UUID | None
    employee_release_id: UUID
    task_input_digest: Checksum
    task_input_manifest_checksum: Checksum
    task_version: Annotated[int, Field(strict=True, ge=1)]
    task_risk_level: Text
    approval_id: UUID
    approval_type: Literal["deliver_result", "agent_plan"]
    round: Annotated[int, Field(strict=True, ge=1)]
    target_action: Text
    subject_digest: Checksum
    input_revision_id: UUID | None
    artifact_id: UUID | None
    artifact_version: Annotated[int, Field(strict=True, ge=1)] | None
    risk_level: Text
    approver_principal_id: UUID
    escalation_principal_id: UUID | None
    deadline_at: AwareDatetime
    child_workflow_id: Text
    child_run_id: Text
    principal_actor_type: Literal["human"]
    principal_status: Literal["active"]


class ApprovalDecisionAuthorizationEnvelope(FrozenContract):
    profile: Literal["gridcrew.approval.decision-authorization-envelope.v1"] = (
        "gridcrew.approval.decision-authorization-envelope.v1"
    )
    stage: Literal["temporal_decision"] = "temporal_decision"
    initial: ModelAuthorizationEnvelope = Field(repr=False)
    final: ModelAuthorizationEnvelope = Field(repr=False)
    message: ApprovalCommandMessage = Field(repr=False)
    command: CapturedApprovalCommand = Field(repr=False)
    sources: ApprovalDecisionSources = Field(repr=False)
    decision_id: UUID
    outcome: ApprovalWorkflowOutcome = Field(repr=False)

    @model_validator(mode="after")
    def bounded_decision(self) -> Self:
        if (
            self.initial.egress is not None
            or self.final.egress is not None
            or len(self.initial.checks) != 1
            or not 1 <= len(self.final.checks) <= 2
            or self.outcome.decision == "timed_out"
        ):
            raise ValueError("Human decision captures only its actual initial and final IAM")
        raw = approval_authorization_bytes(self)
        decode_json(raw, max_bytes=262144, max_depth=32, max_nodes=32768)
        return self


class ApprovalDecisionAuthorizationBinding(FrozenContract):
    profile: Literal["gridcrew.approval.decision-authorization-reference.v1"] = (
        "gridcrew.approval.decision-authorization-reference.v1"
    )
    stage: Literal["temporal_decision"] = "temporal_decision"
    evidence_id: UUID
    evidence_checksum: Checksum


class ApprovalDecisionAuthorizationDocument(FrozenContract):
    profile: Literal["gridcrew.approval.decision-authorization.v1"] = (
        "gridcrew.approval.decision-authorization.v1"
    )
    stage: Literal["temporal_decision"] = "temporal_decision"
    tenant_id: UUID
    organization_id: UUID | None
    workspace_id: UUID | None
    task_id: UUID
    approval_id: UUID
    round: Annotated[int, Field(strict=True, ge=1)]
    command_id: UUID
    decision_id: UUID
    actor_principal_id: UUID
    decision: HumanDecision
    subject_digest: Checksum
    command_checksum: Checksum
    outcome_checksum: Checksum
    source_checksum: Checksum
    workflow_id: Text
    run_id: Text
    confirmed_at: AwareDatetime
    evaluator_checksum: Checksum
    check_count: Annotated[int, Field(strict=True, ge=2, le=3)]
    object_key: Annotated[str, Field(min_length=1, max_length=1024)]
    body_checksum: Checksum
    body_bytes: Annotated[int, Field(strict=True, ge=1, le=262144)]


def approval_authorization_bytes(value: BaseModel) -> bytes:
    return json.dumps(
        value.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode()


def approval_authorization_checksum(value: BaseModel) -> str:
    return hashlib.sha256(approval_authorization_bytes(value)).hexdigest()


def approval_authorization_identity(command_id: UUID) -> UUID:
    return uuid5(command_id, "decision-authorization")


def approval_authorization_key(
    environment: str, document: ApprovalDecisionAuthorizationDocument
) -> str:
    if re.fullmatch(r"[a-z0-9_-]+", environment) is None:
        raise ValueError("Explicit approval authorization environment is required")
    return (
        f"{environment}/tenants/{document.tenant_id}/approval-authorizations/"
        f"{document.command_id}/{document.body_checksum}.bin"
    )
