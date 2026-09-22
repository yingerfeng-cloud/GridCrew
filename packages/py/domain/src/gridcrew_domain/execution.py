"""Framework-free M2 execution facts and invariants."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from uuid import UUID

from gridcrew_domain.entities import TenantScope, _require_business_key, _require_real_uuid


class EmployeeReleaseStatus(StrEnum):
    EXECUTABLE = "executable"
    REVOKED = "revoked"


class TaskRiskLevel(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class DispatchKind(StrEnum):
    START = "start"
    UPDATE = "update"
    SIGNAL = "signal"
    SCHEDULE_CONTROL = "schedule_control"


class CommandPhase(StrEnum):
    PERSISTED = "persisted"
    DELIVERY_UNKNOWN = "delivery_unknown"
    ACCEPTED = "accepted"
    PROCESSING = "processing"
    COMPLETED = "completed"
    REJECTED = "rejected"


@dataclass(frozen=True, slots=True)
class EmployeeReleaseSnapshot:
    id: UUID
    tenant_id: UUID
    employee_id: UUID
    release_version: int
    workflow_type: str
    workflow_build_id: str
    workflow_contract_version: int
    input_schema: Mapping[str, object]
    output_schema: Mapping[str, object]
    dependency_manifest: Mapping[str, object]
    checksum: str
    source_kind: str
    status: EmployeeReleaseStatus = EmployeeReleaseStatus.EXECUTABLE

    def __post_init__(self) -> None:
        _require_real_uuid(self.id, "employee_release_id")
        TenantScope(self.tenant_id)
        _require_real_uuid(self.employee_id, "employee_id")
        if self.release_version < 1 or self.workflow_contract_version < 1:
            raise ValueError("release and workflow contract versions must be at least 1")
        if not self.workflow_type.strip() or not self.workflow_build_id.strip():
            raise ValueError("workflow identity must not be blank")
        if self.source_kind != "acceptance_import":
            raise ValueError("M2 only supports controlled acceptance imports")
        if len(self.checksum) != 64 or any(
            character not in "0123456789abcdef" for character in self.checksum
        ):
            raise ValueError("checksum must be a lowercase SHA-256 digest")
        object.__setattr__(self, "input_schema", MappingProxyType(dict(self.input_schema)))
        object.__setattr__(self, "output_schema", MappingProxyType(dict(self.output_schema)))
        object.__setattr__(
            self, "dependency_manifest", MappingProxyType(dict(self.dependency_manifest))
        )


@dataclass(frozen=True, slots=True)
class TaskIdentity:
    id: UUID
    tenant_id: UUID
    business_key: str
    organization_id: UUID
    workspace_id: UUID
    requester_principal_id: UUID
    owner_principal_id: UUID
    employee_release_id: UUID
    risk_level: TaskRiskLevel
    version: int = 1

    def __post_init__(self) -> None:
        _require_real_uuid(self.id, "task_id")
        TenantScope(self.tenant_id)
        _require_business_key(self.business_key)
        for field_name, value in (
            ("organization_id", self.organization_id),
            ("workspace_id", self.workspace_id),
            ("requester_principal_id", self.requester_principal_id),
            ("owner_principal_id", self.owner_principal_id),
            ("employee_release_id", self.employee_release_id),
        ):
            _require_real_uuid(value, field_name)
        if self.version < 1:
            raise ValueError("task version must be at least 1")


@dataclass(frozen=True, slots=True)
class ExecutionSequence:
    run_generation: int
    run_sequence: int
    chain_sequence: int

    def __post_init__(self) -> None:
        if min(self.run_generation, self.run_sequence, self.chain_sequence) < 1:
            raise ValueError("execution sequences must start at 1")

    def supersedes(self, other: ExecutionSequence) -> bool:
        return (self.run_generation, self.run_sequence) > (
            other.run_generation,
            other.run_sequence,
        )
