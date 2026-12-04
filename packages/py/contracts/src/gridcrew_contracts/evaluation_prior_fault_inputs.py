"""New model-input profile carrying independently verified, bounded prior observations."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, JsonValue, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract, PayloadReference, non_nil_uuid
from gridcrew_contracts.document_connector import OperationKey
from gridcrew_contracts.evaluation_requests import (
    EvaluationIndexedSourceRequest,
    EvaluationRequestInputV2,
)

CASE_INPUT_PROFILE_V3: Literal["gridcrew.m3.synthetic.case-input.v3"] = (
    "gridcrew.m3.synthetic.case-input.v3"
)


class PriorFaultModelFacts(FrozenContract):
    source: Literal["gateway_observed"] = "gateway_observed"
    http_status: Literal[503]
    attempts: Literal[1]
    retries: Literal[0]
    operation_key: OperationKey
    response_sha256: Checksum
    response_bytes: Annotated[int, Field(strict=True, ge=1, le=98304)]
    observed_at: AwareDatetime


class EvaluationPriorFaultInput(FrozenContract):
    observation_id: UUID
    record_checksum: Checksum
    archive: PayloadReference
    evidence_id: UUID
    facts: PriorFaultModelFacts

    @model_validator(mode="after")
    def real_identity(self) -> Self:
        non_nil_uuid(self.observation_id, "prior fault observation")
        non_nil_uuid(self.evidence_id, "prior fault Evidence")
        return self


class EvaluationRequestInputV3(FrozenContract):
    profile: Literal["gridcrew.m3.synthetic.case-input.v3"] = CASE_INPUT_PROFILE_V3
    request_manifest_checksum: Checksum
    goal: Annotated[str, Field(min_length=1, max_length=2000)]
    parameters: dict[str, JsonValue]
    request_encoding: Literal["zero-based-user-sources.requested_locators.v1"] = (
        "zero-based-user-sources.requested_locators.v1"
    )
    requests: tuple[EvaluationIndexedSourceRequest, ...] = Field(max_length=31)
    prior_observations: tuple[EvaluationPriorFaultInput, ...] = Field(
        default=(), max_length=1, exclude_if=lambda value: not value
    )

    @model_validator(mode="after")
    def original_input_semantics(self) -> Self:
        EvaluationRequestInputV2(
            request_manifest_checksum=self.request_manifest_checksum,
            goal=self.goal,
            parameters=self.parameters,
            requests=self.requests,
        )
        return self


def parse_evaluation_request_input(
    raw: bytes,
) -> EvaluationRequestInputV2 | EvaluationRequestInputV3:
    """Select the preserved explicit profile, never a newest-default interpretation."""
    import json

    value = json.loads(raw)
    if isinstance(value, dict) and value.get("profile") == CASE_INPUT_PROFILE_V3:
        return EvaluationRequestInputV3.model_validate(value)
    return EvaluationRequestInputV2.model_validate(value)
