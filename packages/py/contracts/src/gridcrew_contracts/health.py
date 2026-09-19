"""Health and dependency boundary schemas."""

from enum import StrEnum

from pydantic import Field

from gridcrew_contracts.base import ContractModel


class ServiceStatus(StrEnum):
    OK = "ok"
    DEGRADED = "degraded"
    UNAVAILABLE = "unavailable"
    DISABLED = "disabled"
    UNKNOWN = "unknown"


class DependencyName(StrEnum):
    API = "api"
    POSTGRESQL = "postgresql"
    TEMPORAL = "temporal"
    S3 = "s3"
    OTEL = "otel"
    WORKER_AGENT = "worker_agent"
    WORKER_TOOL = "worker_tool"
    WORKER_ARTIFACT = "worker_artifact"


class DependencyStatus(ContractModel):
    name: DependencyName
    status: ServiceStatus
    latency_ms: float | None = Field(default=None, ge=0)
    message: str | None = None


class HealthResponse(ContractModel):
    status: ServiceStatus
    service: str
    version: str
    dependencies: list[DependencyStatus] = Field(default_factory=list)
    correlation_id: str
    trace_id: str
    request_id: str


class SystemInfo(ContractModel):
    name: str = "GridCrew"
    release: str
    environment: str
    service: str
    smoke_endpoint_enabled: bool
