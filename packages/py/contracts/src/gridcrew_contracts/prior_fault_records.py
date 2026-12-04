"""Server-owned diagnostic receipts; uploads and caller labels are not provenance."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import (
    AssetScopeContract,
    Checksum,
    FrozenContract,
    PayloadReference,
    non_nil_uuid,
)
from gridcrew_contracts.evaluation import CaseId
from gridcrew_contracts.evaluation_suites import DatasetVersionReference
from gridcrew_contracts.prior_fault_observations import (
    PriorFaultObservationV1,
    PriorFaultProbeRequestV1,
    prior_fault_observation_identity,
)

PRIOR_FAULT_ARCHIVE_MAX_BYTES = 262144


class CapturePriorFaultRequestV1(FrozenContract):
    scope: AssetScopeContract
    dataset: DatasetVersionReference
    case_id: CaseId
    probe: PriorFaultProbeRequestV1

    @model_validator(mode="after")
    def exact_workspace(self) -> Self:
        if (
            self.scope.workspace_id is None
            or self.scope.organization_id is None
            or self.probe.read.environment.scope.tenant_id != self.scope.tenant_id
            or self.probe.read.environment.scope.organization_id
            not in (None, self.scope.organization_id)
            or self.probe.read.environment.scope.workspace_id not in (None, self.scope.workspace_id)
            or self.probe.read.connector.scope.tenant_id != self.scope.tenant_id
            or self.probe.tool.scope.tenant_id != self.scope.tenant_id
            or len(self.probe.read.operation_key) > 248
            or any(
                ref.scope.organization_id not in (None, self.scope.organization_id)
                or ref.scope.workspace_id not in (None, self.scope.workspace_id)
                for ref in (self.probe.tool, self.probe.read.connector)
            )
        ):
            raise ValueError("Prior fault capture needs its exact governed workspace")
        return self


class PriorFaultIntentV1(FrozenContract):
    id: UUID
    tenant_id: UUID
    actor_id: UUID
    request: CapturePriorFaultRequestV1
    request_checksum: Checksum
    producer_checksum: Checksum
    created_at: AwareDatetime

    @model_validator(mode="after")
    def identities(self) -> Self:
        for identity in (self.id, self.tenant_id, self.actor_id):
            non_nil_uuid(identity, "prior fault intent identity")
        if (
            self.tenant_id != self.request.scope.tenant_id
            or self.id
            != prior_fault_observation_identity(
                self.tenant_id, self.request.probe.read.operation_key
            )
        ):
            raise ValueError("Prior fault intent must retain its exact tenant")
        return self


class PriorFaultArchiveV1(FrozenContract):
    profile: Literal["gridcrew.m3.prior-fault.archive.v1"] = "gridcrew.m3.prior-fault.archive.v1"
    intent: PriorFaultIntentV1
    observation: PriorFaultObservationV1
    response_base64: Annotated[str, Field(max_length=131072)] = Field(repr=False)
    opening_raw: Annotated[str, Field(min_length=1, max_length=98304)] = Field(repr=False)
    opening_observed_at: AwareDatetime
    closing_raw: Annotated[str, Field(min_length=1, max_length=98304)] | None = Field(
        default=None, repr=False
    )
    closing_observed_at: AwareDatetime | None = None
    journal_gateway_checksum: Checksum

    @model_validator(mode="after")
    def exact_observation(self) -> Self:
        i, o = self.intent, self.observation
        if (
            o.request != i.request.probe
            or o.id != i.id
            or o.tenant_id != i.tenant_id
            or o.actor_principal_id != i.actor_id
            or o.scope != i.request.scope
            or o.started_at < i.created_at
            or self.opening_observed_at > o.started_at
            or (self.closing_raw is None) != (self.closing_observed_at is None)
            or (self.closing_observed_at is not None and self.closing_observed_at < o.completed_at)
        ):
            raise ValueError("Prior fault archive must retain its original capture identity")
        return self


class PriorFaultRecordV1(FrozenContract):
    profile: Literal["gridcrew.m3.prior-fault.record.v1"] = "gridcrew.m3.prior-fault.record.v1"
    intent: PriorFaultIntentV1
    observation: PriorFaultObservationV1
    archive: PayloadReference
    upload_evidence_id: UUID
    archive_size_bytes: Annotated[int, Field(strict=True, ge=1, le=PRIOR_FAULT_ARCHIVE_MAX_BYTES)]
    recorded_at: AwareDatetime

    @model_validator(mode="after")
    def exact_receipt(self) -> Self:
        non_nil_uuid(self.upload_evidence_id, "prior fault upload Evidence")
        i, o = self.intent, self.observation
        if (
            o.request != i.request.probe
            or o.id != i.id
            or o.tenant_id != i.tenant_id
            or o.actor_principal_id != i.actor_id
            or o.scope != i.request.scope
            or self.recorded_at < o.completed_at
        ):
            raise ValueError("Prior fault record must retain its server observation")
        return self
