"""Private complete source prefixes after closed native parents; never case verdicts."""

import base64
import binascii
import hashlib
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
from gridcrew_contracts.evaluation_journals import EvaluationJournalAnchor
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.model_execution import NativeReference
from gridcrew_contracts.service_journals import (
    JournalDiagnosticRequest,
    Sequence,
    ServiceJournalPage,
)

JOURNAL_CLOSING_KIND = "evaluation_journal_closing_v1"
ARCHIVE_MAX_BYTES = 262144


class JournalArchiveReference(FrozenContract):
    artifact: PayloadReference
    upload_evidence_id: UUID
    uploaded_by: UUID
    size_bytes: Annotated[int, Field(strict=True, ge=1, le=ARCHIVE_MAX_BYTES)]

    @model_validator(mode="after")
    def concrete_upload(self) -> Self:
        non_nil_uuid(self.upload_evidence_id, "upload_evidence_id")
        non_nil_uuid(self.uploaded_by, "uploaded_by")
        return self


class ClosedEvaluationCaseBoundary(FrozenContract):
    round_number: Annotated[int, Field(strict=True, ge=1, le=3)]
    case_id: CaseId
    task_id: UUID
    namespace: NativeReference
    workflow_id: NativeReference
    final_run_id: NativeReference
    run_ids: tuple[NativeReference, ...] = Field(min_length=1, max_length=32)
    status: Literal["completed", "failed", "canceled", "terminated", "timed_out"]
    closed_at: AwareDatetime
    native_source_checksum: Checksum
    # A closed parent can still have an abandoned Activity or unknown physical
    # outcome. Preserve it; closure does not establish quiescence or zero effects.
    unsettled_native_activities: Annotated[int, Field(strict=True, ge=0, le=8192)]

    @model_validator(mode="after")
    def concrete_chain(self) -> Self:
        non_nil_uuid(self.task_id, "task_id")
        if len(set(self.run_ids)) != len(self.run_ids) or self.run_ids[-1] != self.final_run_id:
            raise ValueError("closed case must retain its entire original distinct Run chain")
        return self


class EvaluationJournalNativeBoundary(FrozenContract):
    profile: Literal["gridcrew.evaluation.closed-native-boundary.v1"] = (
        "gridcrew.evaluation.closed-native-boundary.v1"
    )
    run_id: UUID
    run_checksum: Checksum
    cases: tuple[ClosedEvaluationCaseBoundary, ...] = Field(min_length=1, max_length=180)
    unstarted_task_ids: tuple[UUID, ...] = Field(
        default=(), max_length=179, exclude_if=lambda v: not v
    )

    @model_validator(mode="after")
    def complete_cohort(self) -> Self:
        non_nil_uuid(self.run_id, "run_id")
        ids = {c.task_id for c in self.cases}
        if (
            len(ids) != len(self.cases)
            or len({(c.round_number, c.case_id) for c in self.cases}) != len(ids)
            or len(ids) + len(self.unstarted_task_ids) != 180
            or tuple(sorted(set(self.unstarted_task_ids))) != self.unstarted_task_ids
            or ids.intersection(self.unstarted_task_ids)
        ):
            raise ValueError("native boundary requires all 180 distinct original assignments")
        if self.unstarted_task_ids:
            return self
        cohorts = [{c.case_id for c in self.cases if c.round_number == r} for r in (1, 2, 3)]
        if len(cohorts[0]) != 60 or not cohorts[0] == cohorts[1] == cohorts[2]:
            raise ValueError("native boundary must contain the same 60 cases in all three rounds")
        return self


class EvaluationJournalNativePart(FrozenContract):
    profile: Literal["gridcrew.evaluation.closed-native-part.v1"] = (
        "gridcrew.evaluation.closed-native-part.v1"
    )
    run_id: UUID
    run_checksum: Checksum
    round_number: Annotated[int, Field(strict=True, ge=1, le=3)]
    cases: tuple[ClosedEvaluationCaseBoundary, ...] = Field(min_length=1, max_length=60)

    @model_validator(mode="after")
    def complete_round(self) -> Self:
        if (
            any(c.round_number != self.round_number for c in self.cases)
            or len({c.case_id for c in self.cases}) != len(self.cases)
            or len({c.task_id for c in self.cases}) != len(self.cases)
        ):
            raise ValueError("native archive part requires distinct original cases of one round")
        return self


class EvaluationJournalClosingPage(FrozenContract):
    profile: Literal["gridcrew.evaluation.journal-closing-page.v1"] = (
        "gridcrew.evaluation.journal-closing-page.v1"
    )
    collection_id: UUID
    run_id: UUID
    run_checksum: Checksum
    request: JournalDiagnosticRequest
    raw_response: Annotated[str, Field(min_length=1, max_length=1048576, repr=False)]
    observed_at: AwareDatetime
    gateway_checksum: Checksum

    def page(self) -> ServiceJournalPage:
        return ServiceJournalPage.model_validate(
            decode_json(self.raw_response, max_bytes=1048576, max_depth=24, max_nodes=32768)
        )

    @model_validator(mode="after")
    def exact_wire(self) -> Self:
        non_nil_uuid(self.collection_id, "collection_id")
        non_nil_uuid(self.run_id, "run_id")
        if self.page().request != self.request.input:
            raise ValueError("closing page must preserve its exact original request echo")
        return self


class EvaluationJournalRawChunk(FrozenContract):
    profile: Literal["gridcrew.evaluation.journal-wire-chunk.v1"] = (
        "gridcrew.evaluation.journal-wire-chunk.v1"
    )
    collection_id: UUID
    run_id: UUID
    run_checksum: Checksum
    source_index: Annotated[int, Field(strict=True, ge=0, le=31)]
    page_index: Annotated[int, Field(strict=True, ge=0, le=31)]
    chunk_index: Annotated[int, Field(strict=True, ge=0, le=7)]
    checksum: Checksum
    content_base64: Annotated[str, Field(min_length=4, max_length=174764, repr=False)]

    @property
    def content(self) -> bytes:
        return base64.b64decode(self.content_base64, validate=True)

    @model_validator(mode="after")
    def bounded_original_bytes(self) -> Self:
        try:
            raw = self.content
        except (ValueError, binascii.Error):
            raise ValueError("journal chunk requires valid encoded bytes") from None
        if not 1 <= len(raw) <= 131072 or hashlib.sha256(raw).hexdigest() != self.checksum:
            raise ValueError("journal chunk checksum or byte bound differs")
        return self


class EvaluationJournalPageArchive(FrozenContract):
    profile: Literal["gridcrew.evaluation.journal-page-archive.v1"] = (
        "gridcrew.evaluation.journal-page-archive.v1"
    )
    collection_id: UUID
    run_id: UUID
    run_checksum: Checksum
    source_index: Annotated[int, Field(strict=True, ge=0, le=31)]
    page_index: Annotated[int, Field(strict=True, ge=0, le=31)]
    request: JournalDiagnosticRequest
    raw_checksum: Checksum
    raw_size_bytes: Annotated[int, Field(strict=True, ge=1, le=1048576)]
    chunks: tuple[JournalArchiveReference, ...] = Field(min_length=1, max_length=8)
    observed_at: AwareDatetime
    gateway_checksum: Checksum


class EvaluationJournalClosingSource(FrozenContract):
    profile: Literal["gridcrew.evaluation.journal-closing-source.v1"] = (
        "gridcrew.evaluation.journal-closing-source.v1"
    )
    collection_id: UUID
    run_id: UUID
    run_checksum: Checksum
    opening: EvaluationJournalAnchor
    document_through: Sequence
    publication_through: Sequence
    window_checksum: Checksum
    pages: tuple[JournalArchiveReference, ...] = Field(min_length=1, max_length=32)
    admission_seal: JournalArchiveReference | None = Field(
        default=None, exclude_if=lambda v: v is None
    )

    @model_validator(mode="after")
    def forward_window(self) -> Self:
        if (
            self.document_through < self.opening.document_sequence
            or self.publication_through < self.opening.publication_sequence
            or len({(p.artifact.artifact_id, p.artifact.artifact_version) for p in self.pages})
            != len(self.pages)
        ):
            raise ValueError("closing source requires its entire distinct forward prefix")
        return self


class EvaluationJournalClosingDocument(FrozenContract):
    profile: Literal["gridcrew.evaluation.journal-closing.v1"] = (
        "gridcrew.evaluation.journal-closing.v1"
    )
    collection_id: UUID
    run_id: UUID
    run_checksum: Checksum
    scope: AssetScopeContract
    opening_artifact: PayloadReference
    native_boundaries: tuple[JournalArchiveReference, ...] = Field(min_length=1, max_length=180)
    unstarted_task_ids: tuple[UUID, ...] = Field(
        default=(), max_length=179, exclude_if=lambda v: not v
    )
    native_boundary_checksum: Checksum
    checkpoint_selection_checksum: Checksum | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    sources: tuple[JournalArchiveReference, ...] = Field(min_length=1, max_length=32)
    collector_id: UUID
    collector_checksum: Checksum
    admission_boundary: Literal["open_prefix", "exclusive_source_sealed"] = Field(
        default="open_prefix", exclude_if=lambda v: v == "open_prefix"
    )
    # Full source windows contain all failures and unassigned requests. No filtering
    # is permitted, and this layer has not yet reconciled every entry with every call.
    attribution: Literal["unreconciled_all_entries_retained"] = "unreconciled_all_entries_retained"
    service_journal_verification: Literal["not_verified"] = "not_verified"
    assessment: Literal["not_scored"] = "not_scored"

    @model_validator(mode="after")
    def original_run(self) -> Self:
        if tuple(sorted(set(self.unstarted_task_ids))) != self.unstarted_task_ids or (
            not self.unstarted_task_ids and len(self.native_boundaries) < 3
        ):
            raise ValueError("Journal closing must identify the complete registered coverage")
        for value in (self.collection_id, self.run_id, self.collector_id):
            non_nil_uuid(value, "closing identity")
        return self


class EvaluationJournalClosingReceipt(FrozenContract):
    collection_id: UUID
    run_id: UUID
    run_checksum: Checksum
    manifest: JournalArchiveReference
    evidence_id: UUID
    link_id: UUID
    created_by: UUID
    created_at: AwareDatetime
    assessment: Literal["not_scored"] = "not_scored"

    @model_validator(mode="after")
    def concrete_capture(self) -> Self:
        for value in (
            self.collection_id,
            self.run_id,
            self.evidence_id,
            self.link_id,
            self.created_by,
        ):
            non_nil_uuid(value, "closing receipt identity")
        return self
