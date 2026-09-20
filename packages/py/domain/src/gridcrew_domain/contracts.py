"""Contracts frozen in M1 without creating a second execution state machine."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from uuid import UUID

from gridcrew_domain.entities import TenantScope, VersionedReference, _require_real_uuid


@dataclass(frozen=True, slots=True)
class CapabilityReference:
    """Stable version reference for Skill, Workflow, Tool, Connector, or policy."""

    kind: str
    reference: VersionedReference

    def __post_init__(self) -> None:
        if self.kind not in {"skill", "workflow", "tool", "connector", "model_policy"}:
            raise ValueError("unsupported capability kind")


@dataclass(frozen=True, slots=True)
class EmployeeReleaseReference:
    tenant_id: UUID
    employee_id: UUID
    release: VersionedReference

    def __post_init__(self) -> None:
        TenantScope(self.tenant_id)
        _require_real_uuid(self.employee_id, "employee_id")


@dataclass(frozen=True, slots=True)
class WorkflowExecutionReference:
    namespace: str
    workflow_id: str
    run_id: str
    workflow_type: str
    task_queue: str

    def __post_init__(self) -> None:
        values = (
            self.namespace,
            self.workflow_id,
            self.run_id,
            self.workflow_type,
            self.task_queue,
        )
        if any(not value.strip() for value in values):
            raise ValueError("workflow execution reference fields must not be blank")


@dataclass(frozen=True, slots=True)
class TaskContract:
    tenant_id: UUID
    task_id: UUID
    employee_release: EmployeeReleaseReference
    goal: str
    inputs: Mapping[str, object]
    risk_level: str
    deliverable_references: tuple[UUID, ...] = ()

    def __post_init__(self) -> None:
        TenantScope(self.tenant_id)
        _require_real_uuid(self.task_id, "task_id")
        if self.employee_release.tenant_id != self.tenant_id:
            raise ValueError("employee release must belong to the task tenant")
        if not self.goal.strip():
            raise ValueError("goal must not be blank")
        if self.risk_level not in {"low", "medium", "high", "critical"}:
            raise ValueError("unsupported risk level")
        for reference in self.deliverable_references:
            _require_real_uuid(reference, "deliverable_reference")
        object.__setattr__(self, "inputs", MappingProxyType(dict(self.inputs)))


class ApprovalDecision(StrEnum):
    APPROVED = "approved"
    REJECTED = "rejected"
    CHANGES_REQUESTED = "changes_requested"


@dataclass(frozen=True, slots=True)
class ApprovalContract:
    tenant_id: UUID
    approval_id: UUID
    round: int
    risk_level: str
    decision: ApprovalDecision
    conditions: tuple[str, ...]
    execution_authorized: bool

    def __post_init__(self) -> None:
        TenantScope(self.tenant_id)
        _require_real_uuid(self.approval_id, "approval_id")
        if self.round < 1:
            raise ValueError("approval round must be at least 1")
        if self.risk_level not in {"low", "medium", "high", "critical"}:
            raise ValueError("unsupported risk level")
        if self.execution_authorized and self.decision is not ApprovalDecision.APPROVED:
            raise ValueError("only an approved decision can authorize execution")
