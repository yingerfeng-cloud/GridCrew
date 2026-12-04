"""Original exclusive-source seal bytes, kept independently from a closing verdict."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.service_fences import ServiceAdmissionSeal, ServiceFenceRequest


class EvaluationJournalFenceObservation(FrozenContract):
    profile: Literal["gridcrew.evaluation.source-admission-observation.v1"] = (
        "gridcrew.evaluation.source-admission-observation.v1"
    )
    collection_id: UUID
    run_id: UUID
    run_checksum: Checksum
    source_index: Annotated[int, Field(strict=True, ge=0, le=31)]
    request: ServiceFenceRequest
    raw_response: Annotated[str, Field(min_length=1, max_length=16384, repr=False)]
    observed_at: AwareDatetime
    gateway_checksum: Checksum

    def seal(self) -> ServiceAdmissionSeal:
        return ServiceAdmissionSeal.model_validate(
            decode_json(self.raw_response, max_bytes=16384, max_depth=16, max_nodes=1024)
        )

    @model_validator(mode="after")
    def original_owner(self) -> Self:
        if (
            self.seal().request != self.request.input
            or self.request.input.exclusive_owner != self.run_id
        ):
            raise ValueError("Admission observation must preserve its exact Run owner/request")
        return self
