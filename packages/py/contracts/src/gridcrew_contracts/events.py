"""Versioned event envelope reserved for platform events."""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import Field

from gridcrew_contracts.base import ContractModel


class EventEnvelope(ContractModel):
    event_id: UUID
    event_type: str
    event_version: int = Field(ge=1)
    occurred_at: datetime
    producer: str
    tenant_id: UUID | None = None
    correlation_id: str
    trace_id: str
    payload: dict[str, Any]
