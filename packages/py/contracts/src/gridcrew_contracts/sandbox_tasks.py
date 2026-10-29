"""Single candidate Task inputs and immutable provenance; never evaluation qualification."""

import hashlib
from typing import Annotated, Literal, Self
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import (
    AssetScopeContract,
    Checksum,
    FrozenContract,
    PayloadReference,
    PositiveInteger,
    non_nil_uuid,
)
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.evaluation import CaseId
from gridcrew_contracts.execution import TaskView
from gridcrew_contracts.formal_tasks import RoundKey
from gridcrew_contracts.task_agent_assignments import TaskAgentHumanAssignment
from gridcrew_contracts.task_agent_inputs import TaskAgentInputManifest

SANDBOX_TASK_NAMESPACE = uuid5(NAMESPACE_URL, "gridcrew/m3/sandbox-task/v1")


def sandbox_task_identity(tenant: UUID, actor: UUID, key: str) -> UUID:
    return uuid5(
        SANDBOX_TASK_NAMESPACE, f"{tenant}:{actor}:{hashlib.sha256(key.encode()).hexdigest()}"
    )


def sandbox_round_identity(tenant: UUID, release: UUID, key: str) -> UUID:
    return uuid5(SANDBOX_TASK_NAMESPACE, f"budget-round:{tenant}:{release}:{key}")


class SandboxDatasetPin(FrozenContract):
    dataset_id: UUID
    version: PositiveInteger
    checksum: Checksum

    @model_validator(mode="after")
    def identity(self) -> Self:
        non_nil_uuid(self.dataset_id, "dataset_id")
        return self


class CreateSandboxTaskRequest(FrozenContract):
    candidate_checksum: Checksum
    dataset: SandboxDatasetPin
    case_id: CaseId
    budget_round_key: RoundKey
    human_approval: TaskAgentHumanAssignment | None = None
    reason: Annotated[str, Field(min_length=1, max_length=512)]

    @model_validator(mode="after")
    def bounded_reason(self) -> Self:
        if self.reason != self.reason.strip() or "\x00" in self.reason:
            raise ValueError("Sandbox reason must be trimmed and contain no null byte")
        return self


class SandboxTaskResult(FrozenContract):
    purpose: Literal["sandbox"] = "sandbox"
    counts_toward_evaluation: Literal[False] = False
    task: TaskView


class SandboxInputCopy(FrozenContract):
    original: PayloadReference
    isolated: PayloadReference

    @model_validator(mode="after")
    def equal_bytes_distinct_identity(self) -> Self:
        if self.original.checksum != self.isolated.checksum or (
            self.original.artifact_id == self.isolated.artifact_id
        ):
            raise ValueError("Sandbox copies require distinct Artifact identities and equal bytes")
        return self


class SandboxTaskBindingDocument(FrozenContract):
    schema_version: Literal[1] = 1
    task_id: UUID
    scope: AssetScopeContract
    release_id: UUID
    release_version: PositiveInteger
    dependency_checksum: Checksum
    employee_id: UUID
    owner_principal_id: UUID
    execution_principal_id: UUID
    evaluation_context_id: UUID
    requested_by: UUID
    idempotency_key_checksum: Checksum
    request_checksum: Checksum
    request: CreateSandboxTaskRequest
    input_manifest: TaskAgentInputManifest
    input_digest: Checksum
    copies: tuple[SandboxInputCopy, ...] = Field(min_length=1, max_length=32)
    goal: Annotated[str, Field(min_length=1, max_length=2000)]
    risk_level: Literal["low", "high"]
    round_account_id: UUID
    created_at: AwareDatetime

    @model_validator(mode="after")
    def original_binding(self) -> Self:
        for name in (
            "task_id",
            "release_id",
            "employee_id",
            "owner_principal_id",
            "execution_principal_id",
            "evaluation_context_id",
            "requested_by",
            "round_account_id",
        ):
            non_nil_uuid(getattr(self, name), name)
        m, r = self.input_manifest, self.request
        human = r.human_approval
        if (
            self.scope.organization_id is None
            or self.scope.workspace_id is None
            or self.task_id
            != uuid5(
                SANDBOX_TASK_NAMESPACE,
                f"{self.scope.tenant_id}:{self.requested_by}:{self.idempotency_key_checksum}",
            )
            or (m.purpose, m.employee_id, m.execution_principal_id, m.evaluation_context_id)
            != (
                "sandbox",
                self.employee_id,
                self.execution_principal_id,
                self.evaluation_context_id,
            )
            or tuple(c.isolated for c in self.copies) != (m.goal_input, *m.sources)
            or len({c.original for c in self.copies}) != len(self.copies)
            or m.approver_principal_id != (human.approver_principal_id if human else None)
            or m.escalation_principal_id != (human.escalation_principal_id if human else None)
            or (self.risk_level == "high" and (human is None or not m.require_approval))
            or self.input_digest
            != hashlib.sha256(assembly_bytes(m.model_dump(mode="json"))).hexdigest()
            or self.request_checksum
            != hashlib.sha256(assembly_bytes(r.model_dump(mode="json"))).hexdigest()
            or self.round_account_id
            != sandbox_round_identity(self.scope.tenant_id, self.release_id, r.budget_round_key)
        ):
            raise ValueError("Sandbox binding differs from its original Task, sources or funding")
        return self
