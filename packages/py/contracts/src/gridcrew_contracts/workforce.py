"""M1 position and digital-employee HTTP contracts."""

from __future__ import annotations

from uuid import UUID

from pydantic import Field

from gridcrew_contracts.base import ContractModel
from gridcrew_contracts.platform import ResourceStatus
from gridcrew_contracts.position_blueprints import PositionBlueprint


class PositionTemplateView(ContractModel):
    id: UUID
    tenant_id: UUID
    business_key: str
    current_version: int = Field(ge=1)
    status: ResourceStatus


class PositionTemplateList(ContractModel):
    items: list[PositionTemplateView]
    total: int = Field(ge=0)
    next_cursor: str | None


class PositionTemplateVersionView(ContractModel):
    template_id: UUID
    version: int = Field(ge=1)
    name: str
    responsibilities: list[str]
    schema_version: int = Field(ge=1)
    checksum: str = Field(min_length=64, max_length=64)
    blueprint: PositionBlueprint | None = None


class PositionTemplateVersionList(ContractModel):
    items: list[PositionTemplateVersionView]
    total: int = Field(ge=0)


class PositionTemplateDetail(ContractModel):
    template: PositionTemplateView
    version: PositionTemplateVersionView


class CreatePositionTemplateRequest(ContractModel):
    business_key: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=256)
    responsibilities: list[str] = Field(min_length=1, max_length=64)
    schema_version: int = Field(default=1, ge=1)
    reason: str = Field(min_length=1, max_length=512)


class CreatePositionTemplateVersionRequest(ContractModel):
    expected_current_version: int = Field(ge=1)
    name: str = Field(min_length=1, max_length=256)
    responsibilities: list[str] = Field(min_length=1, max_length=64)
    schema_version: int = Field(default=1, ge=1)
    reason: str = Field(min_length=1, max_length=512)


class PositionView(ContractModel):
    id: UUID
    tenant_id: UUID
    organization_id: UUID
    template_id: UUID
    template_version: int = Field(ge=1)
    business_key: str
    status: ResourceStatus
    version: int = Field(ge=1)


class PositionList(ContractModel):
    items: list[PositionView]
    total: int = Field(ge=0)
    next_cursor: str | None


class CreatePositionRequest(ContractModel):
    organization_id: UUID
    template_id: UUID
    template_version: int = Field(ge=1)
    business_key: str = Field(min_length=1, max_length=128)
    reason: str = Field(min_length=1, max_length=512)


class UpdatePositionRequest(ContractModel):
    expected_version: int = Field(ge=1)
    status: ResourceStatus
    reason: str = Field(min_length=1, max_length=512)


class DigitalEmployeeView(ContractModel):
    id: UUID
    tenant_id: UUID
    principal_id: UUID
    display_name: str
    owner_principal_id: UUID
    position_id: UUID
    organization_id: UUID
    active_release_id: UUID | None
    business_key: str
    status: ResourceStatus
    version: int = Field(ge=1)


class DigitalEmployeeList(ContractModel):
    items: list[DigitalEmployeeView]
    total: int = Field(ge=0)
    next_cursor: str | None


class CreateDigitalEmployeeRequest(ContractModel):
    business_key: str = Field(min_length=1, max_length=128)
    display_name: str = Field(min_length=1, max_length=256)
    owner_principal_id: UUID
    position_id: UUID
    reason: str = Field(min_length=1, max_length=512)


class UpdateDigitalEmployeeRequest(ContractModel):
    expected_version: int = Field(ge=1)
    owner_principal_id: UUID | None = None
    position_id: UUID | None = None
    status: ResourceStatus | None = None
    reason: str = Field(min_length=1, max_length=512)
