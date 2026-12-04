"""Versioned event envelope reserved for platform events."""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import Field

from gridcrew_contracts.base import ContractModel


class EventEnvelope(ContractModel):
    event_id: UUID
    event_type: str
    schema_version: int = Field(ge=1)
    # Scope fields are explicit even for M0's non-business system events.
    tenant_id: UUID | None
    organization_id: UUID | None
    workspace_id: UUID | None
    actor_id: UUID | None
    actor_type: str
    occurred_at: datetime
    producer: str
    correlation_id: str
    causation_id: str | None
    trace_id: str
    idempotency_key: str
    payload: dict[str, Any]
