"""Cross-check an exclusive service seal against original native/M1 source boundaries."""

from typing import Protocol
from uuid import UUID

from gridcrew_contracts.evaluation_journal_closings import (
    EvaluationJournalClosingPage,
    EvaluationJournalClosingSource,
    EvaluationJournalNativeBoundary,
)
from gridcrew_contracts.evaluation_journal_fences import EvaluationJournalFenceObservation
from gridcrew_contracts.evaluation_journals import EvaluationJournalOpeningDocument

from gridcrew_application import AuthorizationSubject, InvalidMutation
from gridcrew_application.evaluation_journals import opening_anchors
from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord


class EvaluationJournalFences(Protocol):
    def verifier_checksum(self) -> str: ...
    async def seal_source(
        self,
        subject: AuthorizationSubject,
        collection_id: UUID,
        record: EvaluationRunReadRecord,
        opening: EvaluationJournalOpeningDocument,
        index: int,
    ) -> EvaluationJournalFenceObservation: ...


def validate_admission_seal(
    record: EvaluationRunReadRecord,
    opening: EvaluationJournalOpeningDocument,
    native: EvaluationJournalNativeBoundary,
    collection_id: UUID,
    index: int,
    source: EvaluationJournalClosingSource,
    pages: tuple[EvaluationJournalClosingPage, ...],
    observation: EvaluationJournalFenceObservation,
) -> None:
    anchor = opening_anchors(opening)[index]
    original = opening.observations[index]
    seal = observation.seal()
    if (
        original.page().exclusive_owner != record.snapshot.run_id
        or (
            observation.collection_id,
            observation.run_id,
            observation.run_checksum,
            observation.source_index,
        )
        != (collection_id, record.snapshot.run_id, record.receipt.checksum, index)
        or (observation.request.connector, observation.request.environment)
        != (original.request.connector, anchor.environment)
        or observation.request.input.request_key
        != f"m3.eval.{record.snapshot.run_id.hex}.seal.{anchor.environment.object_id.hex}"
        or (seal.instance_id, seal.scope) != (anchor.instance_id, anchor.source_scope)
        or seal.request.exclusive_owner != record.snapshot.run_id
        or seal.registered_at > original.observed_at
        or seal.sealed_at < max(c.closed_at for c in native.cases)
        or observation.observed_at < seal.sealed_at
        or any(c.unsettled_native_activities for c in native.cases)
        or not anchor.document_sequence <= seal.document_end_sequence <= source.document_through
        or not anchor.publication_sequence
        <= seal.publication_end_sequence
        <= source.publication_through
        or any(p.observed_at < observation.observed_at for p in pages)
    ):
        raise InvalidMutation(
            "Exclusive source seal differs from the original native/opening window"
        )
    for page in pages:
        body = page.page()
        for entry in body.document_entries:
            if entry.sequence > seal.document_end_sequence and (
                entry.status < 400
                or entry.receipt_id is not None
                or entry.receipt_sha256 is not None
            ):
                raise InvalidMutation("Document source admitted a business result after its seal")
        for publication in body.publication_entries:
            if publication.sequence > seal.publication_end_sequence and (
                publication.status < 400
                or publication.receipt_id is not None
                or publication.receipt_sha256 is not None
                or publication.content_sha256 is not None
            ):
                raise InvalidMutation(
                    "Publication source admitted a business result after its seal"
                )
