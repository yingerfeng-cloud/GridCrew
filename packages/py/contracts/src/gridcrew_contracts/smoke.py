"""Contracts for the M0-only Temporal platform smoke path."""

from datetime import datetime
from uuid import UUID, uuid4

from pydantic import Field

from gridcrew_contracts.base import ContractModel


class SmokeRequest(ContractModel):
    request_id: UUID = Field(default_factory=uuid4)
    fail_tool_attempts: int = Field(default=1, ge=0, le=5)


class SmokeWorkflowInput(ContractModel):
    request_id: str
    correlation_id: str
    trace_id: str
    environment: str
    fail_tool_attempts: int = Field(ge=0, le=5)


class ToolProbeInput(ContractModel):
    request_id: str
    correlation_id: str
    trace_id: str
    fail_attempts: int = Field(ge=0, le=5)


class ToolProbeResult(ContractModel):
    attempt: int = Field(ge=1)
    database_status: str
    worker_service_name: str
    correlation_id: str
    trace_id: str


class ArtifactProbeInput(ContractModel):
    request_id: str
    correlation_id: str
    trace_id: str
    environment: str


class ArtifactProbeResult(ContractModel):
    object_store_status: str
    checksum_verified: bool
    checksum_sha256: str
    object_key: str
    worker_service_name: str
    correlation_id: str
    trace_id: str


class SmokeWorkflowResult(ContractModel):
    workflow_id: str
    run_id: str
    request_id: str
    tool_activity_attempt: int
    database_status: str
    object_store_status: str
    checksum_verified: bool
    correlation_id: str
    trace_id: str
    started_at: datetime
    completed_at: datetime
