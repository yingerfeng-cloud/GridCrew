"""Versioned physical prior-fault observations; no Task, case answer, or execution permission."""

from typing import Annotated, Literal, Self
from uuid import NAMESPACE_URL, UUID, uuid5

from gridcrew_domain.assembly import payload_checksum
from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import (
    AssetScopeContract,
    AssetVersionContract,
    Checksum,
    FrozenContract,
    LogicalKey,
    non_nil_uuid,
)
from gridcrew_contracts.document_connector import (
    ConnectorDiagnosticReadRequest,
    DocumentVersion,
    OperationKey,
)

PRIOR_FAULT_TOOL_BINDING_V1 = "gridcrew.m3.prior-fault.probe.tool.v1"
MAX_PRIOR_FAULT_RESPONSE_BYTES = 98304
PriorFaultUnknownReason = Literal[
    "timeout",
    "transport_failure",
    "response_byte_limit",
    "response_encoding",
    "response_type",
    "response_contract",
    "authorization_changed",
]


def prior_fault_observation_identity(tenant_id: UUID, operation_key: str) -> UUID:
    return uuid5(NAMESPACE_URL, f"gridcrew/prior-fault/v1/{tenant_id}/{operation_key}")


class PriorFaultProbeRequestV1(FrozenContract):
    tool: AssetVersionContract
    read: ConnectorDiagnosticReadRequest

    @model_validator(mode="after")
    def diagnostic_scope(self) -> Self:
        if self.tool.kind != "tool" or any(
            ref.scope.tenant_id != self.tool.scope.tenant_id
            for ref in (self.read.connector, self.read.environment)
        ):
            raise ValueError("Prior fault probe requires one tenant and exact diagnostic versions")
        return self


class PriorFaultDocumentFailureV1(FrozenContract):
    profile: Literal["gridcrew.synthetic-document-fault.v1"]
    request_key: OperationKey
    service_version: Literal["gridcrew.synthetic-document-service.v1"]
    document_key: LogicalKey
    document_version: DocumentVersion
    checksum: Checksum
    status: Annotated[int, Field(strict=True, ge=503, le=503)]
    error: Literal["synthetic_document_unavailable"]
    data_time: AwareDatetime


class PriorFaultObservationV1(FrozenContract):
    profile: Literal["gridcrew.prior-fault.observation.v1"] = "gridcrew.prior-fault.observation.v1"
    id: UUID
    tenant_id: UUID
    actor_principal_id: UUID
    scope: AssetScopeContract
    operation_key: OperationKey
    request: PriorFaultProbeRequestV1 = Field(repr=False)
    request_checksum: Checksum
    tool_implementation_digest: Checksum
    connector_implementation_digest: Checksum
    target_checksum: Checksum
    started_at: AwareDatetime
    completed_at: AwareDatetime
    attempts: Annotated[int, Field(strict=True, ge=1, le=1)] = 1
    retries: Annotated[int, Field(strict=True, ge=0, le=0)] = 0
    outcome: Literal["http_response", "unknown"]
    http_status: Annotated[int, Field(strict=True, ge=100, le=599)] | None
    response_sha256: Checksum
    response_bytes: Annotated[int, Field(strict=True, ge=0, le=MAX_PRIOR_FAULT_RESPONSE_BYTES)]
    response_media_type: Annotated[str, Field(min_length=1, max_length=128)] | None
    response_complete: Annotated[bool, Field(strict=True)]
    authorization_rechecked: Annotated[bool, Field(strict=True)]
    unknown_reason: PriorFaultUnknownReason | None
    fault_response: PriorFaultDocumentFailureV1 | None

    @model_validator(mode="after")
    def physical_capture(self) -> Self:
        for name in ("id", "tenant_id", "actor_principal_id"):
            non_nil_uuid(getattr(self, name), name)
        if (
            self.tenant_id != self.scope.tenant_id
            or self.request_checksum != payload_checksum(self.request.model_dump(mode="json"))
            or self.id != prior_fault_observation_identity(self.tenant_id, self.operation_key)
            or any(
                ref.scope.tenant_id != self.tenant_id
                for ref in (
                    self.request.tool,
                    self.request.read.connector,
                    self.request.read.environment,
                )
            )
            or self.operation_key != self.request.read.operation_key
            or self.completed_at < self.started_at
            or (self.outcome == "unknown") != (self.unknown_reason is not None)
            or (self.outcome == "http_response")
            != (
                self.http_status is not None
                and self.response_complete
                and self.authorization_rechecked
                and self.unknown_reason is None
            )
        ):
            raise ValueError("Prior fault observation needs its exact physical request and outcome")
        fault = self.fault_response
        if fault is not None and (
            self.outcome != "http_response"
            or self.http_status != 503
            or (fault.request_key, fault.document_key, fault.document_version, fault.checksum)
            != (
                self.operation_key,
                self.request.read.input.document_key,
                self.request.read.input.document_version,
                self.request.read.input.expected_checksum,
            )
        ):
            raise ValueError("Prior fault response differs from its one original GET")
        if self.http_status is None and (self.response_complete or self.response_bytes):
            raise ValueError("Unknown HTTP status cannot claim completed response bytes")
        return self
