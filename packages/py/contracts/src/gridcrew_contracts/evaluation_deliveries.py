"""Private final-delivery observations from actual stored bytes, never caller answers."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract, PayloadReference
from gridcrew_contracts.evaluation import CaseId, ObservedFact, SyntheticFixtureReference
from gridcrew_contracts.evaluation_delivery_authorizations import (
    HistoricalDeliveryAuthorizationInventory,
)


class ObservedDeliveryResult(FrozenContract):
    result_id: UUID
    output: PayloadReference
    kind: Literal[
        "file_inspection",
        "file_verification",
        "document_read",
        "document_citation",
        "document_publication",
        "document_facts",
    ]


class EvaluationCaseDeliverySources(FrozenContract):
    profile: Literal["gridcrew.evaluation.case-delivery-sources.v1"] = (
        "gridcrew.evaluation.case-delivery-sources.v1"
    )
    run_id: UUID
    run_checksum: Checksum
    round_number: Annotated[int, Field(strict=True, ge=1, le=3)]
    case_id: CaseId
    task_id: UUID
    native_source_checksum: Checksum
    content_source_checksum: Checksum
    sql_source_checksum: Checksum
    verifier_checksum: Checksum
    verification: Literal["not_recorded", "recorded_graph_verified", "not_recheckable"]
    effective_final_delivery: Annotated[bool, Field(strict=True)]
    output: PayloadReference | None = None
    evidence_id: UUID | None = None
    evidence_checksum: Checksum | None = None
    result_sources: tuple[ObservedDeliveryResult, ...] = Field(default=(), max_length=8)
    references: tuple[SyntheticFixtureReference, ...] = Field(default=(), max_length=32)
    facts: tuple[ObservedFact, ...] = Field(default=(), max_length=32)
    unmapped_result_ids: tuple[UUID, ...] = Field(default=(), max_length=8)
    missing_fact_keys: tuple[str, ...] = Field(default=(), max_length=16)
    unobservable_fact_keys: tuple[str, ...] = Field(default=(), max_length=16)
    assessment: Literal["independent_delivery_observations_only"] = (
        "independent_delivery_observations_only"
    )
    original_authorizations: HistoricalDeliveryAuthorizationInventory | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def actual_graph(self) -> Self:
        if self.verification == "recorded_graph_verified":
            if any(v is None for v in (self.output, self.evidence_id, self.evidence_checksum)):
                raise ValueError(
                    "Recorded delivery observations require actual output and Evidence"
                )
        elif (
            self.effective_final_delivery
            or any(v is not None for v in (self.output, self.evidence_id, self.evidence_checksum))
            or self.result_sources
            or self.references
            or self.facts
        ):
            raise ValueError("Unverified delivery cannot carry verified output observations")
        if (
            len({v.fact_key for v in self.facts}) != len(self.facts)
            or len(set(self.references)) != len(self.references)
            or len({v.result_id for v in self.result_sources}) != len(self.result_sources)
        ):
            raise ValueError("Delivery observation identities must be unique")
        return self
