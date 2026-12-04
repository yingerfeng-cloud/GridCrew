"""Read-only M1 audit event HTTP contracts."""

from datetime import datetime
from uuid import UUID

from pydantic import Field

from gridcrew_contracts.base import ContractModel


class AuditEventView(ContractModel):
    id: UUID
    tenant_id: UUID
    organization_id: UUID | None
    workspace_id: UUID | None
    actor_id: UUID
    actor_type: str
    action: str
    object_type: str
    object_id: UUID
    before_summary: dict[str, object] | None
    after_summary: dict[str, object] | None
    reason: str | None
    result: str
    policy_versions: list[str]
    schema_version: int = Field(ge=1)
    correlation_id: str
    trace_id: str
    occurred_at: datetime


class AuditEventList(ContractModel):
    items: list[AuditEventView]
    total: int = Field(ge=0)
    next_cursor: str | None
