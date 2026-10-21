"""Explicit formal Task requests and immutable original workspace selection facts."""

import hashlib
from typing import Annotated, Literal, Self
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import (
    AssetScopeContract,
    Checksum,
    FrozenContract,
    PayloadReference,
    non_nil_uuid,
)
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.execution import TaskRiskLevel
from gridcrew_contracts.task_agent_inputs import TaskAgentInputManifest

FORMAL_TASK_NAMESPACE = uuid5(NAMESPACE_URL, "gridcrew/m3/formal-task/v1")
RoundKey = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_.-]{0,63}$")]


class FormalTaskTarget(FrozenContract):
    employee_id: UUID
    employee_name: Annotated[str, Field(min_length=1, max_length=256)]
    employee_key: Annotated[str, Field(min_length=1, max_length=128)]
    employee_version: Annotated[int, Field(strict=True, ge=1)]
    employee_release_id: UUID
    release_version: Annotated[int, Field(strict=True, ge=1)]
    release_checksum: Checksum
    activation_revision: Annotated[int, Field(strict=True, ge=1)]


class FormalTaskTargetList(FrozenContract):
    schema_version: Literal[1] = 1
    scope: AssetScopeContract
    items: Annotated[tuple[FormalTaskTarget, ...], Field(max_length=100)]
    next_cursor: UUID | None = None


def formal_task_identity(tenant: UUID, actor: UUID, key: str) -> UUID:
    return uuid5(
        FORMAL_TASK_NAMESPACE, f"{tenant}:{actor}:{hashlib.sha256(key.encode()).hexdigest()}"
    )


def formal_round_identity(tenant: UUID, employee: UUID, workspace: UUID, key: str) -> UUID:
    return uuid5(FORMAL_TASK_NAMESPACE, f"budget-round:{tenant}:{employee}:{workspace}:{key}")


class CreateFormalTaskRequest(FrozenContract):
    schema_version: Literal[2] = 2
    business_key: Annotated[
        str, Field(min_length=1, max_length=128, pattern=r"^[a-z0-9][a-z0-9-]*$")
    ]
    employee_id: UUID
    workspace_id: UUID
    employee_release_id: UUID
    activation_revision: Annotated[int, Field(strict=True, ge=1)]
    release_checksum: Checksum
    goal: Annotated[str, Field(min_length=1, max_length=2000)]
    risk_level: TaskRiskLevel
    goal_input: PayloadReference
    sources: Annotated[tuple[PayloadReference, ...], Field(max_length=31)] = ()
    budget_round_key: RoundKey
    require_approval: Annotated[bool, Field(strict=True)] = False
    approver_principal_id: UUID | None = None
    escalation_principal_id: UUID | None = None
    reason: Annotated[str, Field(min_length=1, max_length=512)]

    @model_validator(mode="after")
    def exact_request(self) -> Self:
        for name in ("employee_id", "workspace_id", "employee_release_id"):
            non_nil_uuid(getattr(self, name), name)
        for name in ("goal", "reason"):
            if "\x00" in getattr(self, name) or getattr(self, name) != getattr(self, name).strip():
                raise ValueError("Formal Task goal and reason must be trimmed")
        if self.risk_level in {"high", "critical"} and not self.require_approval:
            raise ValueError("High-risk formal Tasks require independent human approval")
        if self.require_approval != (self.approver_principal_id is not None):
            raise ValueError("Approval requires its exact primary human assignment")
        if self.escalation_principal_id is not None and (
            not self.require_approval or self.escalation_principal_id == self.approver_principal_id
        ):
            raise ValueError("Escalation requires a distinct primary approval assignment")
        for value in (self.approver_principal_id, self.escalation_principal_id):
            if value is not None:
                non_nil_uuid(value, "approval principal")
        refs = (self.goal_input, *self.sources)
        if len({(r.artifact_id, r.artifact_version) for r in refs}) != len(refs):
            raise ValueError("Formal Task inputs must be distinct immutable Artifact versions")
        return self


class FormalTaskBindingDocument(FrozenContract):
    schema_version: Literal[1] = 1
    task_id: UUID
    scope: AssetScopeContract
    employee_id: UUID
    employee_version: Annotated[int, Field(strict=True, ge=1)]
    execution_principal_id: UUID
    owner_principal_id: UUID
    requested_by: UUID
    idempotency_key_checksum: Checksum
    request_checksum: Checksum
    request: CreateFormalTaskRequest
    input_manifest: TaskAgentInputManifest
    input_digest: Checksum
    release_version: Annotated[int, Field(strict=True, ge=1)]
    dependency_checksum: Checksum
    publication_id: UUID
    activation_event_id: UUID
    activation_operation_id: UUID
    round_account_id: UUID
    created_at: AwareDatetime

    @model_validator(mode="after")
    def original_selection(self) -> Self:
        for name in (
            "task_id",
            "employee_id",
            "execution_principal_id",
            "owner_principal_id",
            "requested_by",
            "publication_id",
            "activation_event_id",
            "activation_operation_id",
            "round_account_id",
        ):
            non_nil_uuid(getattr(self, name), name)
        r, m = self.request, self.input_manifest
        if (
            self.task_id
            != uuid5(
                FORMAL_TASK_NAMESPACE,
                f"{self.scope.tenant_id}:{self.requested_by}:{self.idempotency_key_checksum}",
            )
            or self.scope.organization_id is None
            or self.scope.workspace_id != r.workspace_id
            or self.employee_id != r.employee_id
            or m.purpose != "formal"
            or m.evaluation_context_id is not None
            or (m.employee_id, m.execution_principal_id)
            != (self.employee_id, self.execution_principal_id)
            or (m.goal_input, m.sources) != (r.goal_input, r.sources)
            or (
                m.require_approval,
                m.approver_principal_id,
                m.escalation_principal_id,
            )
            != (r.require_approval, r.approver_principal_id, r.escalation_principal_id)
            or self.input_digest
            != hashlib.sha256(assembly_bytes(m.model_dump(mode="json"))).hexdigest()
            or self.request_checksum
            != hashlib.sha256(assembly_bytes(r.model_dump(mode="json"))).hexdigest()
            or self.round_account_id
            != formal_round_identity(
                self.scope.tenant_id, self.employee_id, r.workspace_id, r.budget_round_key
            )
        ):
            raise ValueError(
                "Formal Task binding differs from its original scope, input or funding"
            )
        return self
