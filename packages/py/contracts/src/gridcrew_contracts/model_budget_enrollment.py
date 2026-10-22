"""Fixed M3 acceptance funding scope, without a balance or permission to send."""

from typing import Literal, Self
from uuid import NAMESPACE_URL, UUID, uuid5

from gridcrew_domain.assembly import payload_checksum
from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import FrozenContract, non_nil_uuid
from gridcrew_contracts.runtime_policies import BudgetLimits

FUNDING_PROFILE: Literal["m3-acceptance-v1"] = "m3-acceptance-v1"
FUNDING_AUTHORIZATION: Literal["gridcrew.m3.user-authorization.20261009.v1"] = (
    "gridcrew.m3.user-authorization.20261009.v1"
)


def funding_enrollment_object_id(tenant_id: UUID) -> UUID:
    return uuid5(NAMESPACE_URL, f"gridcrew:{tenant_id}:{FUNDING_PROFILE}")


def funding_enrollment_request_digest(tenant_id: UUID) -> str:
    return payload_checksum(
        {
            "profile_key": FUNDING_PROFILE,
            "tenant_id": str(tenant_id),
            "authorization_reference": FUNDING_AUTHORIZATION,
            "limits": BudgetLimits().model_dump(mode="json"),
        }
    )


class EnrollModelBudgetPool(FrozenContract):
    """An explicit empty command; callers cannot set tenants, limits or approval flags."""


class ModelBudgetPoolEnrollment(FrozenContract):
    profile_key: Literal["m3-acceptance-v1"] = FUNDING_PROFILE
    tenant_id: UUID
    created_by: UUID
    created_at: AwareDatetime
    authorization_reference: Literal["gridcrew.m3.user-authorization.20261009.v1"] = (
        FUNDING_AUTHORIZATION
    )
    limits: BudgetLimits = Field(default_factory=BudgetLimits)

    @model_validator(mode="after")
    def fixed_approved_envelope(self) -> Self:
        non_nil_uuid(self.tenant_id, "tenant_id")
        non_nil_uuid(self.created_by, "created_by")
        if self.limits != BudgetLimits():
            raise ValueError("M3 funding enrollment must retain the approved CNY envelope")
        return self
