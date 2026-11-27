"""Private journal attribution facts; never caller-supplied scores or zero-effect proof."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import (
    AssetScopeContract,
    AssetVersionContract,
    Checksum,
    FrozenContract,
    LogicalKey,
    PayloadReference,
    PositiveInteger,
    non_nil_uuid,
)
from gridcrew_contracts.document_connector import OperationKey
from gridcrew_contracts.evaluation import CaseId
from gridcrew_contracts.evaluation_journal_closings import EvaluationJournalClosingReceipt
from gridcrew_contracts.service_journals import (
    DocumentJournalEntry,
    PublicationJournalEntry,
    ServiceJournalPage,
)

JournalAttributionStatus = Literal[
    "exact_receipt_match",
    "response_status_match",
    "request_only",
    "mismatch",
    "duplicate_request",
    "ambiguous",
    "unattributed",
    "not_observed_in_window",
]


class HistoricalJournalRequest(FrozenContract):
    dispatch_id: UUID
    registration_id: UUID
    environment: AssetVersionContract
    phase: Literal["document", "preview", "lookup", "write"]
    authorized_at: AwareDatetime
    request_key: OperationKey | None = None
    document_key: str | None = Field(default=None, max_length=128)
    document_version: int | None = Field(default=None, ge=1)
    operation_id: UUID | None = None
    intent_checksum: Checksum | None = None
    expected_content_checksum: Checksum | None = None
    response_status: int | None = Field(default=None, ge=100, le=599)
    receipt_id: UUID | None = None
    receipt_checksum: Checksum | None = None
    response_observed_at: AwareDatetime | None = None
    response_verification: Literal["actual_bytes_verified", "not_recorded"] = "not_recorded"

    @model_validator(mode="after")
    def exact_identity(self) -> Self:
        if self.environment.kind != "connector_environment":
            raise ValueError("A journal request requires its exact original environment")
        if self.phase == "document":
            if any(v is None for v in (self.request_key, self.document_key, self.document_version)):
                raise ValueError("Document attribution requires its actual request identity")
            if self.operation_id is not None or self.intent_checksum is not None:
                raise ValueError("Document attribution cannot claim a publication identity")
        elif (
            self.operation_id is None
            or self.intent_checksum is None
            or any(
                v is not None for v in (self.request_key, self.document_key, self.document_version)
            )
        ):
            raise ValueError("Publication attribution requires its actual operation and intent")
        if self.response_verification == "actual_bytes_verified":
            if self.response_status is None or self.response_observed_at is None:
                raise ValueError("Verified response attribution requires its actual observation")
            if self.response_status == 200 and (
                self.receipt_id is None or self.receipt_checksum is None
            ):
                raise ValueError("A successful response requires its actual receipt bytes")
            if self.response_observed_at < self.authorized_at:
                raise ValueError("A response cannot precede its original authorization")
        elif any(
            v is not None
            for v in (
                self.response_status,
                self.receipt_id,
                self.receipt_checksum,
                self.response_observed_at,
            )
        ):
            raise ValueError("Absent response bytes cannot be replaced by claimed response facts")
        return self


class EvaluationCaseJournalRequests(FrozenContract):
    run_id: UUID
    run_checksum: Checksum
    round_number: Annotated[int, Field(strict=True, ge=1, le=3)]
    case_id: str = Field(min_length=1, max_length=128)
    task_id: UUID
    native_source_checksum: Checksum
    sql_source_checksum: Checksum
    content_source_checksum: Checksum
    requests: tuple[HistoricalJournalRequest, ...] = Field(max_length=640)
    tool_registration_ids: tuple[UUID, ...] = Field(max_length=128)
    unverified_registration_ids: tuple[UUID, ...] = Field(max_length=128)
    unregistered_native_activities: Annotated[int, Field(strict=True, ge=0, le=8192)]
    assessment: Literal["not_scored"] = "not_scored"

    @model_validator(mode="after")
    def unique_dispatches(self) -> Self:
        for values in (
            tuple(r.dispatch_id for r in self.requests),
            self.tool_registration_ids,
            self.unverified_registration_ids,
        ):
            if len(values) != len(set(values)):
                raise ValueError("Historical journal source identities cannot be duplicated")
        return self


class JournalEntryAttribution(FrozenContract):
    source_index: Annotated[int, Field(strict=True, ge=0, le=31)]
    phase: Literal["document", "preview", "lookup", "write"]
    entry: DocumentJournalEntry | PublicationJournalEntry
    candidate_dispatch_ids: tuple[UUID, ...] = Field(max_length=640)
    candidate_preparation_ids: tuple[UUID, ...] = Field(
        default=(), max_length=32, exclude_if=lambda v: not v
    )
    verification: JournalAttributionStatus


class JournalRequestAttribution(FrozenContract):
    task_id: UUID
    dispatch_id: UUID
    source_index: Annotated[int, Field(strict=True, ge=0, le=31)]
    journal_sequences: tuple[int, ...] = Field(max_length=4096)
    verification: JournalAttributionStatus


class PreparationJournalWindow(FrozenContract):
    """Original bounded diagnostic interval; this is not an exclusive source seal.

    The controlled reader must verify these pages against the stored raw archive.
    Shape validation alone does not establish provenance or authorize a request.
    """

    environment: AssetVersionContract
    opening: ServiceJournalPage
    pages: tuple[ServiceJournalPage, ...] = Field(min_length=1, max_length=32)
    isolation: Literal["complete_diagnostic_interval"] = "complete_diagnostic_interval"

    @model_validator(mode="after")
    def complete_interval(self) -> Self:
        opening = self.opening
        env_scope = self.environment.scope
        if (
            self.environment.kind != "connector_environment"
            or env_scope.tenant_id != opening.scope.tenant_id
            or env_scope.organization_id not in (None, opening.scope.organization_id)
            or env_scope.workspace_id not in (None, opening.scope.workspace_id)
        ):
            raise ValueError("Preparation journal requires its original exact environment scope")
        ends = self.pages[0].document_end_sequence, self.pages[0].publication_end_sequence
        cursor = opening.document_end_sequence, opening.publication_end_sequence
        previous_time = opening.captured_at
        for index, page in enumerate(self.pages):
            r = page.request
            if (
                (page.instance_id, page.scope, page.exclusive_owner)
                != (opening.instance_id, opening.scope, opening.exclusive_owner)
                or r.expected_instance_id != opening.instance_id
                or (r.after_document_sequence, r.after_publication_sequence) != cursor
                or any(
                    value not in ((None, end) if index == 0 else (end,))
                    for value, end in zip(
                        (r.through_document_sequence, r.through_publication_sequence),
                        ends,
                        strict=True,
                    )
                )
                or (page.document_end_sequence, page.publication_end_sequence) != ends
                or page.captured_at < previous_time
                or page.complete != (index == len(self.pages) - 1)
            ):
                raise ValueError(
                    "Preparation journal interval changes its original complete fences"
                )
            cursor = page.next_document_sequence, page.next_publication_sequence
            previous_time = page.captured_at
        return self


class PreparationJournalRequest(FrozenContract):
    """One physical prior observation, independently of any Task dispatch or round."""

    observation_id: UUID
    record_checksum: Checksum
    scope: AssetScopeContract
    environment: AssetVersionContract
    instance_id: UUID
    request_key: OperationKey
    document_key: LogicalKey
    document_version: PositiveInteger
    authorized_at: AwareDatetime
    response_observed_at: AwareDatetime
    response_status: Literal[503]
    response_checksum: Checksum
    response_size_bytes: Annotated[int, Field(strict=True, ge=1, le=98304)]
    journal_sequence: PositiveInteger
    window: PreparationJournalWindow

    @model_validator(mode="after")
    def original_observation(self) -> Self:
        non_nil_uuid(self.observation_id, "preparation observation")
        non_nil_uuid(self.instance_id, "preparation instance")
        e, opening = self.environment, self.window.opening
        if (
            self.scope.workspace_id is None
            or e.kind != "connector_environment"
            or e.scope.tenant_id != self.scope.tenant_id
            or e.scope.organization_id not in (None, self.scope.organization_id)
            or e.scope.workspace_id not in (None, self.scope.workspace_id)
            or e != self.window.environment
            or (opening.instance_id, opening.scope) != (self.instance_id, self.scope)
            or not opening.captured_at
            <= self.authorized_at
            <= self.response_observed_at
            <= self.window.pages[-1].captured_at
        ):
            raise ValueError(
                "Prior fault must preserve its actual scope, instance and HTTP interval"
            )
        return self


class PreparationJournalCaseBinding(FrozenContract):
    case_id: CaseId
    goal_input: PayloadReference
    observation_id: UUID
    record_checksum: Checksum

    @model_validator(mode="after")
    def prior_fault_case(self) -> Self:
        non_nil_uuid(self.observation_id, "preparation observation")
        if not self.case_id.endswith("-S05"):
            raise ValueError("Prior fault attribution is confined to the original S05 cases")
        return self


class EvaluationPriorFaultJournalSources(FrozenContract):
    """Server-reconstructed immutable Run/Dataset/case bindings, never caller labels."""

    run_id: UUID
    run_checksum: Checksum
    scope: AssetScopeContract
    dataset_id: UUID
    dataset_version: PositiveInteger
    dataset_checksum: Checksum
    observations: tuple[PreparationJournalRequest, ...] = Field(min_length=1, max_length=32)
    bindings: tuple[PreparationJournalCaseBinding, ...] = Field(min_length=1, max_length=3)

    @model_validator(mode="after")
    def physical_observations_once(self) -> Self:
        non_nil_uuid(self.run_id, "preparation Run")
        non_nil_uuid(self.dataset_id, "preparation Dataset")
        observations = {o.observation_id: o for o in self.observations}
        if (
            len(observations) != len(self.observations)
            or len({b.case_id for b in self.bindings}) != len(self.bindings)
            or {b.observation_id for b in self.bindings} != observations.keys()
            or any(o.scope != self.scope for o in self.observations)
            or any(
                b.record_checksum != observations[b.observation_id].record_checksum
                for b in self.bindings
            )
        ):
            raise ValueError("Prior journal ownership needs unique exact immutable case bindings")
        return self


class PreparationJournalEntryAttribution(FrozenContract):
    window_observation_id: UUID
    instance_id: UUID
    entry: DocumentJournalEntry | PublicationJournalEntry
    candidate_observation_ids: tuple[UUID, ...] = Field(max_length=32)
    verification: JournalAttributionStatus


class PreparationJournalRequestAttribution(FrozenContract):
    observation_id: UUID
    instance_id: UUID
    journal_sequences: tuple[int, ...] = Field(max_length=4096)
    verification: JournalAttributionStatus


class EvaluationPreparationJournalReconciliation(FrozenContract):
    sources: EvaluationPriorFaultJournalSources
    entries: tuple[PreparationJournalEntryAttribution, ...] = Field(max_length=8192)
    requests: tuple[PreparationJournalRequestAttribution, ...] = Field(max_length=32)
    verification: Literal["all_observed_requests_matched", "requires_review"]


class EvaluationJournalReconciliation(FrozenContract):
    closing: EvaluationJournalClosingReceipt
    collector_checksum: Checksum
    verifier_checksum: Checksum
    original_source_checksum: Checksum
    cases: tuple[EvaluationCaseJournalRequests, ...] = Field(min_length=1, max_length=180)
    unstarted_task_ids: tuple[UUID, ...] = Field(
        default=(), max_length=179, exclude_if=lambda v: not v
    )
    entries: tuple[JournalEntryAttribution, ...] = Field(max_length=262144)
    requests: tuple[JournalRequestAttribution, ...] = Field(max_length=115200)
    preparation: EvaluationPreparationJournalReconciliation | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    unsettled_native_activities: Annotated[int, Field(strict=True, ge=0, le=1474560)]
    service_journal_verification: Literal["all_observed_requests_matched", "requires_review"]
    zero_effects_verification: Literal[
        "not_established", "exclusive_sources_fenced_and_reconciled"
    ] = "not_established"
    admission_source_checksum: Checksum | None = Field(default=None, exclude_if=lambda v: v is None)
    assessment: Literal["not_scored"] = "not_scored"

    @model_validator(mode="after")
    def actual_fenced_sources(self) -> Self:
        ids = {c.task_id for c in self.cases}
        if (
            len(ids) != len(self.cases)
            or len(ids) + len(self.unstarted_task_ids) != 180
            or tuple(sorted(set(self.unstarted_task_ids))) != self.unstarted_task_ids
            or ids.intersection(self.unstarted_task_ids)
        ):
            raise ValueError("Reconciliation requires every registered Task exactly once")
        fenced = self.zero_effects_verification == "exclusive_sources_fenced_and_reconciled"
        if fenced != (self.admission_source_checksum is not None) or (
            fenced
            and (
                self.service_journal_verification != "all_observed_requests_matched"
                or self.unsettled_native_activities
            )
        ):
            raise ValueError(
                "Fenced attribution requires original source seals and no unsettled Activity"
            )
        return self
