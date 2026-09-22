"""M2 execution and controlled EmployeeRelease HTTP contracts."""

from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from pydantic import Field

from gridcrew_contracts.base import ContractModel


class ImportAcceptanceEmployeeReleaseRequest(ContractModel):
    employee_id: UUID
    release_version: int = Field(ge=1)
    policy_references: list[str] = Field(min_length=1, max_length=32)
    reason: str = Field(min_length=1, max_length=512)


class EmployeeReleaseView(ContractModel):
    id: UUID
    tenant_id: UUID
    employee_id: UUID
    release_version: int = Field(ge=1)
    workflow_type: Literal["DigitalEmployeeTaskWorkflow"]
    workflow_build_id: str
    workflow_contract_version: int = Field(ge=1)
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]
    policy_references: list[str]
    dependency_manifest: dict[str, Any]
    checksum: str = Field(pattern="^[0-9a-f]{64}$")
    source_kind: Literal["acceptance_import"]
    status: Literal["executable", "revoked"]


class EmployeeReleaseList(ContractModel):
    items: list[EmployeeReleaseView]
    total: int = Field(ge=0)
    next_cursor: str | None
