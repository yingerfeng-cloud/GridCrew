"""Private final-delivery observations from actual stored bytes, never caller answers."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from gridcrew_contracts.assembly import Checksum, FrozenContract, PayloadReference
from gridcrew_contracts.evaluation import CaseId, ObservedFact, SyntheticFixtureReference
from gridcrew_contracts.evaluation_delivery_authorizations import (
    HistoricalDeliveryAuthorizationInventory,
)
from gridcrew_contracts.execution import InspectTaskArtifactResult


class ObservedDeliveryResult(FrozenContract):
    result_id: UUID
    output: PayloadReference
    kind: Literal[
        "file_inspection_v3",
        "file_verification_v3",
        "file_inspection_v2",
        "file_verification_v2",
        "file_inspection",
        "file_verification",
        "document_read",
        "document_citation",
        "document_publication",
        "document_facts",
        "delivery_review",
    ]
    # For multi-source tasks, the inspected file comes from the downloaded Skill
    # output. Older observations omit it and cannot prove an indexed step name.
    inspected_file: PayloadReference | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def file_verification_result(self) -> Self:
        if self.inspected_file is not None and self.kind not in {
            "file_verification",
            "file_verification_v2",
            "file_verification_v3",
        }:
            raise ValueError("Only a file verification result can identify its inspected file")
        return self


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
    # Independent original SQL receipt, returned only after the complete stored
    # graph and its actual Artifact bytes have been rechecked. Older archives
    # omit it and cannot supply the missing native content comparison.
    original_receipt: InspectTaskArtifactResult | None = Field(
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
            or self.original_receipt is not None
        ):
            raise ValueError("Unverified delivery cannot carry verified output observations")
        receipt = self.original_receipt
        if receipt is not None:
            summary = receipt.content_summary
            if (
                self.output is None
                or (
                    receipt.task_id,
                    receipt.output_artifact_id,
                    receipt.output_artifact_version,
                    receipt.output_checksum,
                    receipt.evidence_id,
                )
                != (
                    self.task_id,
                    self.output.artifact_id,
                    self.output.artifact_version,
                    self.output.checksum,
                    self.evidence_id,
                )
                or set(summary) != {"profile", "step_count", "tool_operations", "manifest_checksum"}
                or not isinstance(summary["profile"], str)
                or summary["profile"]
                not in {
                    "gridcrew.task.agent.delivery.v1",
                    "gridcrew.task.agent.delivery.v2",
                    "gridcrew.task.agent.delivery.v3",
                    "gridcrew.task.agent.delivery.v4",
                    "gridcrew.task.agent.delivery.v5",
                }
                or type(summary["step_count"]) is not int
                or summary["step_count"] != len(self.result_sources)
                or not 1 <= summary["step_count"] <= 8
                or type(summary["tool_operations"]) is not int
                or not 0 <= summary["tool_operations"] <= 4
                or summary["manifest_checksum"] != self.output.checksum
            ):
                raise ValueError("Original delivery receipt must match its verified bounded graph")
        if (
            len({v.fact_key for v in self.facts}) != len(self.facts)
            or len(set(self.references)) != len(self.references)
            or len({v.result_id for v in self.result_sources}) != len(self.result_sources)
        ):
            raise ValueError("Delivery observation identities must be unique")
        return self
