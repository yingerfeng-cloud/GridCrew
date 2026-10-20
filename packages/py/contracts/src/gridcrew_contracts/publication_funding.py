"""Opaque shared-funding observations for authorized publishers, never a release permit."""

from typing import Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract, non_nil_uuid

FundingStatus = Literal["passed", "failed", "unknown"]
FundingReason = Literal[
    "funding_not_enrolled",
    "funding_accounts_missing",
    "funding_unused",
    "funding_counter_mismatch",
    "funding_invalid_graph",
    "funding_limit_exceeds_authorization",
    "funding_ceiling_exceeded",
    "funding_reservations_unresolved",
]


class PublicationFundingView(FrozenContract):
    release_id: UUID
    employee_id: UUID
    tenant_id: UUID
    candidate_checksum: Checksum
    profile_key: Literal["m3-acceptance-v1"] = "m3-acceptance-v1"
    status: FundingStatus
    reasons: tuple[FundingReason, ...] = Field(max_length=8)
    source_checksum: Checksum | None
    observed_at: AwareDatetime
    scope: Literal["shared_funding_observation_without_balances"] = (
        "shared_funding_observation_without_balances"
    )
    publication_qualification: Literal["not_issued"] = "not_issued"

    @model_validator(mode="after")
    def explicit_knowledge(self) -> Self:
        for value in (self.release_id, self.employee_id, self.tenant_id):
            non_nil_uuid(value, "publication funding identity")
        if (
            len(set(self.reasons)) != len(self.reasons)
            or (self.status == "passed") != (not self.reasons)
            or (self.source_checksum is None) != (self.reasons == ("funding_not_enrolled",))
        ):
            raise ValueError("Funding observation must preserve missing and failed source facts")
        return self
