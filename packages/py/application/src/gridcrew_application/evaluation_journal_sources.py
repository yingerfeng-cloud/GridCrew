"""Current authorized reads of the original closing graph, without recapture or execution."""

import asyncio
import hashlib
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from gridcrew_contracts.assembly import AssetVersionContract
from gridcrew_contracts.evaluation_journal_closings import (
    EvaluationJournalClosingDocument,
    EvaluationJournalClosingPage,
    EvaluationJournalClosingReceipt,
    EvaluationJournalClosingSource,
    EvaluationJournalNativeBoundary,
    EvaluationJournalNativePart,
    EvaluationJournalPageArchive,
    EvaluationJournalRawChunk,
    JournalArchiveReference,
)
from gridcrew_contracts.evaluation_journal_fences import EvaluationJournalFenceObservation
from gridcrew_contracts.evaluation_journals import EvaluationJournalOpeningDocument
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application import AuthorizationSubject, InvalidMutation
from gridcrew_application.evaluation_cohorts import required_evaluation_tasks
from gridcrew_application.evaluation_journal_archives import EvaluationJournalArchives
from gridcrew_application.evaluation_journal_boundaries import (
    EvaluationJournalNativeBoundaries,
    journal_native_boundary_checksum,
)
from gridcrew_application.evaluation_journal_closings import validate_source_pages
from gridcrew_application.evaluation_journal_fences import validate_admission_seal
from gridcrew_application.evaluation_journals import opening_anchors, opening_snapshot_checksum
from gridcrew_application.evaluation_run_queries import (
    EvaluationRunQueryService,
    EvaluationRunReadRecord,
)


@dataclass(frozen=True)
class JournalStoredCollection:
    receipt: EvaluationJournalClosingReceipt
    environments: tuple[AssetVersionContract, ...]
    collector_checksum: str
    native_boundary_checksum: str
    source_checksum: str


class EvaluationJournalSourceStore(Protocol):
    async def read_metadata(
        self, subject: AuthorizationSubject, record: EvaluationRunReadRecord, collection_id: UUID
    ) -> JournalStoredCollection: ...

    async def authorize_sources(
        self, subject: AuthorizationSubject, opening: EvaluationJournalOpeningDocument
    ) -> None: ...


@dataclass(frozen=True)
class CapturedJournalSources:
    record: EvaluationRunReadRecord
    metadata: JournalStoredCollection
    manifest: EvaluationJournalClosingDocument
    opening: EvaluationJournalOpeningDocument
    native: EvaluationJournalNativeBoundary
    pages: tuple[tuple[EvaluationJournalClosingPage, ...], ...]
    fences: tuple[EvaluationJournalFenceObservation, ...] = ()

    @property
    def checksum(self) -> str:
        return payload_checksum(
            {
                "metadata": self.metadata.source_checksum,
                "manifest": payload_checksum(self.manifest.model_dump(mode="json")),
                "opening": payload_checksum(self.opening.model_dump(mode="json")),
                "native": payload_checksum(self.native.model_dump(mode="json")),
                "pages": [
                    [
                        {
                            **p.model_dump(mode="json", exclude={"raw_response"}),
                            "raw_checksum": hashlib.sha256(
                                p.raw_response.encode("utf-8")
                            ).hexdigest(),
                        }
                        for p in source
                    ]
                    for source in self.pages
                ],
                **(
                    {"admission_fences": [f.model_dump(mode="json") for f in self.fences]}
                    if self.fences
                    else {}
                ),
            }
        )


class EvaluationJournalCapturedSourceService:
    def __init__(
        self,
        queries: EvaluationRunQueryService,
        native: EvaluationJournalNativeBoundaries,
        archives: EvaluationJournalArchives,
        store: EvaluationJournalSourceStore,
    ) -> None:
        self._queries, self._native, self._archives, self._store = queries, native, archives, store

    async def read_case_boundary(
        self,
        subject: AuthorizationSubject,
        run_id: UUID,
        round_number: int,
        case_id: str,
        reference: JournalArchiveReference,
    ) -> EvaluationJournalNativePart:
        record = await self._queries._read(subject, run_id)
        part = await self._native.read_archived_case(
            subject, record, round_number, case_id, self._archives, reference
        )
        if await self._queries._read(subject, run_id) != record:
            raise InvalidMutation("The original Run changed during archived case verification")
        return part

    async def _page(
        self,
        subject: AuthorizationSubject,
        record: EvaluationRunReadRecord,
        collection: UUID,
        source: int,
        number: int,
        reference: JournalArchiveReference,
    ) -> EvaluationJournalClosingPage:
        page = await self._archives.read(
            subject, record.snapshot.scope, reference, EvaluationJournalPageArchive
        )
        identity = (collection, record.snapshot.run_id, record.receipt.checksum, source, number)
        if (
            page.collection_id,
            page.run_id,
            page.run_checksum,
            page.source_index,
            page.page_index,
        ) != identity:
            raise InvalidMutation("Archived journal page belongs to another original source")
        parts = []
        for index, pin in enumerate(page.chunks):
            part = await self._archives.read(
                subject, record.snapshot.scope, pin, EvaluationJournalRawChunk
            )
            if (
                part.collection_id,
                part.run_id,
                part.run_checksum,
                part.source_index,
                part.page_index,
                part.chunk_index,
            ) != (*identity, index) or (
                index < len(page.chunks) - 1 and len(part.content) != 131072
            ):
                raise InvalidMutation("Archived journal chunk changes or truncates its page")
            parts.append(part.content)
        raw = b"".join(parts)
        if len(raw) != page.raw_size_bytes or hashlib.sha256(raw).hexdigest() != page.raw_checksum:
            raise InvalidMutation("Archived journal bytes differ from their original checksum")
        return EvaluationJournalClosingPage(
            collection_id=collection,
            run_id=record.snapshot.run_id,
            run_checksum=record.receipt.checksum,
            request=page.request,
            raw_response=raw.decode("utf-8"),
            observed_at=page.observed_at,
            gateway_checksum=page.gateway_checksum,
        )

    async def read(
        self, subject: AuthorizationSubject, run_id: UUID, collection_id: UUID
    ) -> CapturedJournalSources:
        try:
            async with asyncio.timeout(1200):
                return await self._read(subject, run_id, collection_id)
        except (ValueError, UnicodeError):
            raise InvalidMutation("Archived journal graph contains invalid source data") from None
        except TimeoutError:
            raise InvalidMutation("Archived journal source read exceeded its time bound") from None

    async def has_complete_window(
        self, subject: AuthorizationSubject, run_id: UUID, collection_id: UUID
    ) -> bool:
        record, _, _, document = await self._read_opening_and_closing(
            subject, run_id, collection_id
        )
        return set(document.unstarted_task_ids) == (
            {assignment.task_id for assignment in record.receipt.tasks}
            - required_evaluation_tasks(record)
        )

    async def _read_opening_and_closing(
        self, subject: AuthorizationSubject, run_id: UUID, collection_id: UUID
    ) -> tuple[
        EvaluationRunReadRecord,
        JournalStoredCollection,
        EvaluationJournalOpeningDocument,
        EvaluationJournalClosingDocument,
    ]:
        record = await self._queries._read(subject, run_id)
        metadata = await self._store.read_metadata(subject, record, collection_id)
        receipt, pin = metadata.receipt, record.snapshot.journal_opening
        if pin is None or pin.captured_by != record.receipt.created_by:
            raise InvalidMutation("Archived journal has no original pre-dispatch opening")
        opening = await self._archives.read(
            subject,
            record.snapshot.scope,
            JournalArchiveReference(
                artifact=pin.artifact,
                upload_evidence_id=pin.upload_evidence_id,
                uploaded_by=pin.captured_by,
                size_bytes=pin.size_bytes,
            ),
            EvaluationJournalOpeningDocument,
        )
        if (
            (
                opening.run_id,
                opening.scope,
                opening.snapshot_checksum,
                opening.captured_by,
                opening.collector_checksum,
                opening_anchors(opening),
            )
            != (
                run_id,
                record.snapshot.scope,
                opening_snapshot_checksum(record.snapshot),
                pin.captured_by,
                pin.collector_checksum,
                pin.anchors,
            )
            or pin.snapshot_checksum != opening.snapshot_checksum
            or {r for o in opening.observations for r in o.covered_environments}
            != set(metadata.environments)
        ):
            raise InvalidMutation("Archived journal opening differs from original Run/Suite")
        await self._store.authorize_sources(subject, opening)
        document = await self._archives.read(
            subject, record.snapshot.scope, receipt.manifest, EvaluationJournalClosingDocument
        )
        if (
            document.collection_id,
            document.run_id,
            document.run_checksum,
            document.scope,
            document.opening_artifact,
            document.collector_id,
            document.collector_checksum,
            document.native_boundary_checksum,
        ) != (
            collection_id,
            run_id,
            record.receipt.checksum,
            record.snapshot.scope,
            pin.artifact,
            receipt.created_by,
            metadata.collector_checksum,
            metadata.native_boundary_checksum,
        ) or len(document.sources) != len(opening.observations):
            raise InvalidMutation(
                "Archived journal manifest differs from committed source Evidence"
            )
        return record, metadata, opening, document

    async def _read(
        self, subject: AuthorizationSubject, run_id: UUID, collection_id: UUID
    ) -> CapturedJournalSources:
        record, metadata, opening, document = await self._read_opening_and_closing(
            subject, run_id, collection_id
        )
        # Original producer hashes are provenance. Reading an old immutable capture
        # must not assert that today's reader produced it, or require live credentials.
        parts = [
            await self._archives.read(subject, document.scope, ref, EvaluationJournalNativePart)
            for ref in document.native_boundaries
        ]
        if any((p.run_id, p.run_checksum) != (run_id, record.receipt.checksum) for p in parts) or [
            p.round_number for p in parts
        ] != sorted(p.round_number for p in parts):
            raise InvalidMutation("Archived journal native parts change original rounds")
        native = EvaluationJournalNativeBoundary(
            run_id=run_id,
            run_checksum=record.receipt.checksum,
            cases=tuple(c for part in parts for c in part.cases),
            unstarted_task_ids=document.unstarted_task_ids,
        )
        if journal_native_boundary_checksum(native) != document.native_boundary_checksum:
            raise InvalidMutation("Archived journal native cohort checksum differs")
        pages = []
        fences = []
        anchors = opening_anchors(opening)
        for index, ref in enumerate(document.sources):
            source = await self._archives.read(
                subject, document.scope, ref, EvaluationJournalClosingSource
            )
            if (source.collection_id, source.run_id, source.run_checksum, source.opening) != (
                collection_id,
                run_id,
                record.receipt.checksum,
                anchors[index],
            ):
                raise InvalidMutation("Archived journal source changes its original boundary")
            original = tuple(
                [
                    await self._page(subject, record, collection_id, index, number, p)
                    for number, p in enumerate(source.pages)
                ]
            )
            if validate_source_pages(
                record, opening, collection_id, index, original, source.window_checksum
            ) != (source.document_through, source.publication_through):
                raise InvalidMutation("Archived journal source does not cover its complete window")
            pages.append(original)
            if (source.admission_seal is not None) != (
                document.admission_boundary == "exclusive_source_sealed"
            ):
                raise InvalidMutation("Original admission boundary does not cover every source")
            if source.admission_seal is not None:
                seal = await self._archives.read(
                    subject,
                    document.scope,
                    source.admission_seal,
                    EvaluationJournalFenceObservation,
                )
                validate_admission_seal(
                    record, opening, native, collection_id, index, source, original, seal
                )
                fences.append(seal)
        if (
            await self._native.read(subject, record, interrupted=bool(native.unstarted_task_ids))
            != native
        ):
            raise InvalidMutation("Original native cohort changed after journal capture")
        if await self._queries._read(subject, run_id) != record:
            raise InvalidMutation("Original Run changed during archived journal reads")
        await self._store.authorize_sources(subject, opening)
        if await self._store.read_metadata(subject, record, collection_id) != metadata:
            raise InvalidMutation("Journal Evidence or original Suite changed during source reads")
        return CapturedJournalSources(
            record, metadata, document, opening, native, tuple(pages), tuple(fences)
        )
