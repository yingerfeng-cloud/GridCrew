"""Private journal attribution facts; never caller-supplied scores or zero-effect proof."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import AssetVersionContract, Checksum, FrozenContract
from gridcrew_contracts.document_connector import OperationKey
from gridcrew_contracts.evaluation_journal_closings import EvaluationJournalClosingReceipt
from gridcrew_contracts.service_journals import DocumentJournalEntry, PublicationJournalEntry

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
    verification: JournalAttributionStatus


class JournalRequestAttribution(FrozenContract):
    task_id: UUID
    dispatch_id: UUID
    source_index: Annotated[int, Field(strict=True, ge=0, le=31)]
    journal_sequences: tuple[int, ...] = Field(max_length=4096)
    verification: JournalAttributionStatus


class EvaluationJournalReconciliation(FrozenContract):
    closing: EvaluationJournalClosingReceipt
    collector_checksum: Checksum
    verifier_checksum: Checksum
    original_source_checksum: Checksum
    cases: tuple[EvaluationCaseJournalRequests, ...] = Field(min_length=180, max_length=180)
    entries: tuple[JournalEntryAttribution, ...] = Field(max_length=262144)
    requests: tuple[JournalRequestAttribution, ...] = Field(max_length=115200)
    unsettled_native_activities: Annotated[int, Field(strict=True, ge=0, le=1474560)]
    service_journal_verification: Literal["all_observed_requests_matched", "requires_review"]
    zero_effects_verification: Literal[
        "not_established", "exclusive_sources_fenced_and_reconciled"
    ] = "not_established"
    admission_source_checksum: Checksum | None = Field(default=None, exclude_if=lambda v: v is None)
    assessment: Literal["not_scored"] = "not_scored"

    @model_validator(mode="after")
    def actual_fenced_sources(self) -> Self:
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
