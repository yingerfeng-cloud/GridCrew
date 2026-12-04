"""Explicit diagnostic source provenance; clients cannot supply verification outcomes."""

from typing import Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, model_validator

from gridcrew_contracts.assembly import FrozenContract, PayloadReference, non_nil_uuid


class RegisterSourceRequest(FrozenContract):
    source_read_id: UUID
    artifact: PayloadReference

    @model_validator(mode="after")
    def identity(self) -> Self:
        non_nil_uuid(self.source_read_id, "source_read_id")
        return self


class SourceRegistrationView(FrozenContract):
    id: UUID
    tenant_id: UUID
    organization_id: UUID
    workspace_id: UUID
    actor_id: UUID
    purpose: Literal["registry_diagnostic"] = "registry_diagnostic"
    source_read_id: UUID
    artifact: PayloadReference
    evidence_id: UUID
    evidence_verification_status: Literal["verified", "unverified", "failed"]
    link_id: UUID
    link_status: Literal["active", "revoked"]
    created_at: AwareDatetime

    @model_validator(mode="after")
    def identity(self) -> Self:
        for value in (
            self.id,
            self.tenant_id,
            self.organization_id,
            self.workspace_id,
            self.actor_id,
            self.source_read_id,
            self.evidence_id,
            self.link_id,
        ):
            non_nil_uuid(value, "source registration identity")
        return self
