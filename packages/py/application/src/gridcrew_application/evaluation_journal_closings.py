"""Collect full independent prefixes around all original closed native Task parents.

All raw entries, including failures and unknown ownership, are retained. This is an
immutable observation producer, not an execution coordinator or evaluation scorer.
"""

import asyncio
import base64
import hashlib
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from importlib.resources import files
from typing import Protocol
from uuid import NAMESPACE_URL, UUID, uuid5

from gridcrew_contracts.assembly import AssetVersionContract
from gridcrew_contracts.employee_assembly import assembly_bytes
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
from gridcrew_application.evaluation_journal_archives import EvaluationJournalArchives
from gridcrew_application.evaluation_journal_boundaries import (
    EvaluationJournalNativeBoundaries,
    journal_native_boundary_checksum,
)
from gridcrew_application.evaluation_journal_fences import (
    EvaluationJournalFences,
    validate_admission_seal,
)
from gridcrew_application.evaluation_journals import (
    EvaluationJournalReader,
    opening_anchors,
    opening_snapshot_checksum,
)
from gridcrew_application.evaluation_run_queries import (
    EvaluationRunQueryService,
    EvaluationRunReadRecord,
)

CLOSING_NAMESPACE = uuid5(NAMESPACE_URL, "gridcrew/evaluation-journal-closing/v1")


def journal_collection_id(subject: AuthorizationSubject, run_id: UUID, key: str) -> UUID:
    if not key or key != key.strip() or len(key) > 128:
        raise InvalidMutation("Journal capture requires a bounded stable Idempotency-Key")
    return uuid5(CLOSING_NAMESPACE, f"{subject.tenant_id}:{run_id}:{subject.principal_id}:{key}")


@dataclass(frozen=True, slots=True)
class JournalClosingWireWindow:
    pages: tuple[EvaluationJournalClosingPage, ...]
    checksum: str


class EvaluationJournalWindowReader(Protocol):
    def verifier_checksum(self) -> str: ...

    async def read_source(
        self,
        subject: AuthorizationSubject,
        collection_id: UUID,
        record: EvaluationRunReadRecord,
        opening: EvaluationJournalOpeningDocument,
        index: int,
    ) -> JournalClosingWireWindow: ...


class JournalClosingReservation(Protocol):
    async def environments(self) -> tuple[AssetVersionContract, ...]: ...
    async def existing(self) -> EvaluationJournalClosingReceipt | None: ...
    async def save(
        self, document: EvaluationJournalClosingDocument, manifest: JournalArchiveReference
    ) -> EvaluationJournalClosingReceipt: ...


class EvaluationJournalClosingStore(Protocol):
    def verifier_checksum(self) -> str: ...

    def reserve(
        self, subject: AuthorizationSubject, record: EvaluationRunReadRecord, key: str
    ) -> AbstractAsyncContextManager[JournalClosingReservation]: ...


def closing_collector_checksum(
    reader: EvaluationJournalWindowReader,
    store: EvaluationJournalClosingStore,
    fences: EvaluationJournalFences | None = None,
) -> str:
    return payload_checksum(
        {
            "reader": reader.verifier_checksum(),
            "store": store.verifier_checksum(),
            **({"admission_fences": fences.verifier_checksum()} if fences is not None else {}),
            **{
                f"{package}/{name}": hashlib.sha256(
                    files(package).joinpath(name).read_bytes()
                ).hexdigest()
                for package, name in (
                    ("gridcrew_application", "evaluation_journal_closings.py"),
                    ("gridcrew_application", "evaluation_journal_boundaries.py"),
                    ("gridcrew_application", "evaluation_journal_archives.py"),
                    ("gridcrew_application", "evaluation_native_sources.py"),
                    ("gridcrew_application", "evaluation_model_sources.py"),
                    ("gridcrew_application", "evaluation_run_queries.py"),
                    ("gridcrew_application", "artifacts.py"),
                    ("gridcrew_contracts", "evaluation_journal_closings.py"),
                    ("gridcrew_contracts", "evaluation_native.py"),
                    ("gridcrew_application", "evaluation_journal_fences.py"),
                    ("gridcrew_contracts", "evaluation_journal_fences.py"),
                    ("gridcrew_contracts", "service_fences.py"),
                )
            },
        }
    )


def validate_source_pages(
    record: EvaluationRunReadRecord,
    opening: EvaluationJournalOpeningDocument,
    collection_id: UUID,
    index: int,
    pages: tuple[EvaluationJournalClosingPage, ...],
    checksum: str,
) -> tuple[int, int]:
    anchors = opening_anchors(opening)
    anchor, original = anchors[index], opening.observations[index]
    if not 1 <= len(pages) <= 32:
        raise InvalidMutation("Journal closing requires a complete bounded page window")
    lower_doc, lower_pub = anchor.document_sequence, anchor.publication_sequence
    upper_doc = upper_pub = None
    size = 0
    first = pages[0].request
    root_key = f"m3.eval.{collection_id.hex}.closing.{anchor.environment.object_id.hex}"
    for number, observation in enumerate(pages):
        page, request = observation.page(), observation.request
        raw = observation.raw_response.encode("utf-8")
        size += len(raw)
        if (
            (observation.collection_id, observation.run_id, observation.run_checksum)
            != (collection_id, record.snapshot.run_id, record.receipt.checksum)
            or (request.connector, request.environment)
            != (original.request.connector, anchor.environment)
            or (page.instance_id, page.scope) != (anchor.instance_id, anchor.source_scope)
            or request.input.expected_instance_id != anchor.instance_id
            or (request.input.after_document_sequence, request.input.after_publication_sequence)
            != (lower_doc, lower_pub)
            or request.input.limit != 128
            or request.input.request_key != root_key + (f".p{number}" if number else "")
            or observation.gateway_checksum != pages[0].gateway_checksum
            or size > 8388608
        ):
            raise InvalidMutation("Journal closing page differs from its original fixed source")
        if number == 0:
            if (
                request.input.through_document_sequence is not None
                or request.input.through_publication_sequence is not None
            ):
                raise InvalidMutation(
                    "First closing page cannot accept a caller-selected upper bound"
                )
            upper_doc, upper_pub = page.document_end_sequence, page.publication_end_sequence
        elif (
            request.input.through_document_sequence,
            request.input.through_publication_sequence,
        ) != (upper_doc, upper_pub) or (
            page.document_end_sequence,
            page.publication_end_sequence,
        ) != (upper_doc, upper_pub):
            raise InvalidMutation("Journal closing upper bounds changed between archived pages")
        if page.complete != (number == len(pages) - 1):
            raise InvalidMutation("Journal closing cannot omit pages or append after completion")
        lower_doc, lower_pub = page.next_document_sequence, page.next_publication_sequence
    expected = payload_checksum(
        {
            "request": first.model_dump(mode="json"),
            "pages": [hashlib.sha256(p.raw_response.encode("utf-8")).hexdigest() for p in pages],
            "verifier_checksum": pages[0].gateway_checksum,
        }
    )
    if (
        expected != checksum
        or upper_doc is None
        or upper_pub is None
        or upper_doc - anchor.document_sequence > 4096
        or upper_pub - anchor.publication_sequence > 4096
    ):
        raise InvalidMutation("Journal closing window checksum or row bound differs")
    return upper_doc, upper_pub


class EvaluationJournalClosingService:
    def __init__(
        self,
        queries: EvaluationRunQueryService,
        native: EvaluationJournalNativeBoundaries,
        admission: EvaluationJournalReader,
        windows: EvaluationJournalWindowReader,
        archives: EvaluationJournalArchives,
        store: EvaluationJournalClosingStore,
        *,
        fences: EvaluationJournalFences | None = None,
    ) -> None:
        self._queries, self._native, self._admission, self._windows = (
            queries,
            native,
            admission,
            windows,
        )
        self._archives, self._store = archives, store
        self._fences = fences

    async def _opening(
        self,
        subject: AuthorizationSubject,
        record: EvaluationRunReadRecord,
        environments: tuple[AssetVersionContract, ...],
    ) -> EvaluationJournalOpeningDocument:
        s, pin = record.snapshot, record.snapshot.journal_opening
        if pin is None or pin.captured_by != record.receipt.created_by:
            raise InvalidMutation("Journal closing has no original pre-dispatch source boundary")
        document = await self._archives.read(
            subject,
            s.scope,
            JournalArchiveReference(
                artifact=pin.artifact,
                upload_evidence_id=pin.upload_evidence_id,
                uploaded_by=pin.captured_by,
                size_bytes=pin.size_bytes,
            ),
            EvaluationJournalOpeningDocument,
        )
        if (
            (document.run_id, document.scope, document.captured_by, document.snapshot_checksum)
            != (s.run_id, s.scope, pin.captured_by, opening_snapshot_checksum(s))
            or pin.snapshot_checksum != document.snapshot_checksum
            or pin.collector_checksum != document.collector_checksum
            or pin.anchors != opening_anchors(document)
            or {r for o in document.observations for r in o.covered_environments}
            != set(environments)
        ):
            raise InvalidMutation("Journal opening archive differs from original Run/Suite sources")
        # Current independent collectors keep their own identity. Original captured_by
        # proves origin only; it never impersonates the original requester for reads.
        await self._admission.require_current(subject, document)
        return document

    async def collect(
        self,
        subject: AuthorizationSubject,
        run_id: UUID,
        key: str,
        *,
        checkpoints: tuple[JournalArchiveReference, ...] = (),
    ) -> EvaluationJournalClosingReceipt:
        return await self._collect(subject, run_id, key, exclusive=False, checkpoints=checkpoints)

    async def capture_case_boundary(
        self, subject: AuthorizationSubject, run_id: UUID, round_number: int, case_id: str
    ) -> JournalArchiveReference:
        """Persist a closed Task's native source before other assigned Tasks finish."""
        record = await self._queries._read(subject, run_id)
        if subject.principal_id == record.snapshot.execution_principal_id:
            raise InvalidMutation("Native case collection requires an independent reader")
        part = await self._native.read_part(subject, record, round_number, (case_id,))
        collection = journal_collection_id(subject, run_id, f"native-case-{part.cases[0].task_id}")
        reference = await self._archives.upload(
            subject, record.snapshot.scope, collection, "native-case", part
        )
        await self._native.read_archived_case(
            subject, record, round_number, case_id, self._archives, reference
        )
        if await self._queries._read(subject, run_id) != record:
            raise InvalidMutation("The original Run changed during native case collection")
        return reference

    async def collect_quiescent(
        self,
        subject: AuthorizationSubject,
        run_id: UUID,
        key: str,
        *,
        checkpoints: tuple[JournalArchiveReference, ...] = (),
        interrupted: bool = False,
    ) -> EvaluationJournalClosingReceipt:
        journal_collection_id(subject, run_id, key)
        if self._fences is None:
            raise InvalidMutation("Exclusive source fencing is not configured")
        prefix = "interrupted-source-" if interrupted else "exclusive-source-"
        fenced_key = prefix + hashlib.sha256(key.encode()).hexdigest()
        return await self._collect(
            subject,
            run_id,
            fenced_key,
            exclusive=True,
            checkpoints=checkpoints,
            interrupted=interrupted,
        )

    async def _collect(
        self,
        subject: AuthorizationSubject,
        run_id: UUID,
        key: str,
        *,
        exclusive: bool,
        checkpoints: tuple[JournalArchiveReference, ...],
        interrupted: bool = False,
    ) -> EvaluationJournalClosingReceipt:
        collection_id = journal_collection_id(subject, run_id, key)
        if len(checkpoints) > 180:
            raise InvalidMutation("Checkpoint selection exceeds the registered native cohort")
        selection = (
            payload_checksum(
                sorted(payload_checksum(p.model_dump(mode="json")) for p in checkpoints)
            )
            if checkpoints
            else None
        )
        try:
            async with asyncio.timeout(1500):
                record = await self._queries._read(subject, run_id)
                if interrupted and subject.principal_id == record.snapshot.execution_principal_id:
                    raise InvalidMutation(
                        "Interrupted journal capture requires an independent reader"
                    )
                async with self._store.reserve(subject, record, key) as reserved:
                    environments = await reserved.environments()
                    opening = await self._opening(subject, record, environments)
                    prior = await reserved.existing()
                    if prior is not None:
                        prior_document = await self._verify(subject, record, opening, prior)
                        if (
                            prior_document.admission_boundary == "exclusive_source_sealed"
                        ) != exclusive:
                            raise InvalidMutation(
                                "Closing replay cannot change its admission boundary"
                            )
                        if prior_document.checkpoint_selection_checksum != selection:
                            raise InvalidMutation(
                                "Closing replay cannot change its checkpoint selection"
                            )
                        if bool(prior_document.unstarted_task_ids) != interrupted:
                            raise InvalidMutation(
                                "Closing replay cannot change its native coverage"
                            )
                        return prior
                    boundary = await self._native.read(subject, record, interrupted=interrupted)
                    if exclusive and any(c.unsettled_native_activities for c in boundary.cases):
                        raise InvalidMutation(
                            "Pending native Activities prevent exclusive source collection"
                        )
                    native_pins = await self._archive_native(
                        subject, record, collection_id, boundary, checkpoints
                    )
                    sources = []
                    for index, anchor in enumerate(opening_anchors(opening)):
                        seal = None
                        seal_pin = None
                        if exclusive:
                            assert self._fences is not None
                            if await self._queries._read(subject, run_id) != record:
                                raise InvalidMutation("Original Run changed before source sealing")
                            await self._admission.require_current(subject, opening)
                            seal = await self._fences.seal_source(
                                subject, collection_id, record, opening, index
                            )
                            seal_pin = await self._archives.upload(
                                subject,
                                record.snapshot.scope,
                                collection_id,
                                f"source-{index}-admission-seal",
                                seal,
                            )
                        window = await self._windows.read_source(
                            subject, collection_id, record, opening, index
                        )
                        through = validate_source_pages(
                            record, opening, collection_id, index, window.pages, window.checksum
                        )
                        pins = []
                        for number, page in enumerate(window.pages):
                            pins.append(
                                await self._archive_page(
                                    subject, record, collection_id, index, number, page
                                )
                            )
                        source = EvaluationJournalClosingSource(
                            collection_id=collection_id,
                            run_id=run_id,
                            run_checksum=record.receipt.checksum,
                            opening=anchor,
                            document_through=through[0],
                            publication_through=through[1],
                            window_checksum=window.checksum,
                            pages=tuple(pins),
                            admission_seal=seal_pin,
                        )
                        if seal is not None:
                            validate_admission_seal(
                                record,
                                opening,
                                boundary,
                                collection_id,
                                index,
                                source,
                                window.pages,
                                seal,
                            )
                        sources.append(
                            await self._archives.upload(
                                subject,
                                record.snapshot.scope,
                                collection_id,
                                f"source-{index}",
                                source,
                            )
                        )
                    assert record.snapshot.journal_opening is not None
                    document = EvaluationJournalClosingDocument(
                        collection_id=collection_id,
                        run_id=run_id,
                        run_checksum=record.receipt.checksum,
                        scope=record.snapshot.scope,
                        opening_artifact=record.snapshot.journal_opening.artifact,
                        native_boundaries=tuple(native_pins),
                        native_boundary_checksum=journal_native_boundary_checksum(boundary),
                        unstarted_task_ids=boundary.unstarted_task_ids,
                        checkpoint_selection_checksum=selection,
                        sources=tuple(sources),
                        collector_id=subject.principal_id,
                        collector_checksum=closing_collector_checksum(
                            self._windows, self._store, self._fences
                        ),
                        admission_boundary="exclusive_source_sealed"
                        if exclusive
                        else "open_prefix",
                    )
                    manifest = await self._archives.upload(
                        subject, record.snapshot.scope, collection_id, "manifest", document
                    )
                    await self._verify_document(subject, record, opening, document)
                    return await reserved.save(document, manifest)
        except TimeoutError:
            raise InvalidMutation(
                "Evaluation journal collection exceeded its total bound"
            ) from None

    async def _archive_native(
        self,
        subject: AuthorizationSubject,
        record: EvaluationRunReadRecord,
        collection_id: UUID,
        boundary: EvaluationJournalNativeBoundary,
        checkpoints: tuple[JournalArchiveReference, ...],
    ) -> tuple[JournalArchiveReference, ...]:
        run_id = record.snapshot.run_id
        registered = {c.task_id: c for c in boundary.cases}
        earlier: dict[UUID, JournalArchiveReference] = {}
        for ref in checkpoints:
            part = await self._archives.read(
                subject, record.snapshot.scope, ref, EvaluationJournalNativePart
            )
            if (
                ref.uploaded_by == record.snapshot.execution_principal_id
                or (part.run_id, part.run_checksum) != (run_id, record.receipt.checksum)
                or len(part.cases) != 1
                or registered.get(part.cases[0].task_id) != part.cases[0]
                or part.cases[0].task_id in earlier
            ):
                raise InvalidMutation("Checkpoint differs from the original native cohort")
            earlier[part.cases[0].task_id] = ref
        native_pins: list[JournalArchiveReference] = []
        for round_number in (1, 2, 3):
            cases = [c for c in boundary.cases if c.round_number == round_number]
            while cases:
                if cases[0].task_id in earlier:
                    native_pins.append(earlier[cases.pop(0).task_id])
                    continue
                size = next((i for i, c in enumerate(cases) if c.task_id in earlier), len(cases))
                while True:
                    part = EvaluationJournalNativePart(
                        run_id=run_id,
                        run_checksum=record.receipt.checksum,
                        round_number=round_number,
                        cases=tuple(cases[:size]),
                    )
                    try:
                        assembly_bytes(part.model_dump(mode="json"))
                    except ValueError:
                        pass
                    else:
                        break
                    size //= 2
                    if not size:
                        raise InvalidMutation("One native boundary exceeds its archive bound")
                native_pins.append(
                    await self._archives.upload(
                        subject,
                        record.snapshot.scope,
                        collection_id,
                        f"native-{len(native_pins)}",
                        part,
                    )
                )
                del cases[:size]
        return tuple(native_pins)

    async def _verify(
        self,
        subject: AuthorizationSubject,
        record: EvaluationRunReadRecord,
        opening: EvaluationJournalOpeningDocument,
        receipt: EvaluationJournalClosingReceipt,
    ) -> EvaluationJournalClosingDocument:
        document = await self._archives.read(
            subject, record.snapshot.scope, receipt.manifest, EvaluationJournalClosingDocument
        )
        if (receipt.collection_id, receipt.run_id, receipt.run_checksum, receipt.created_by) != (
            document.collection_id,
            record.snapshot.run_id,
            record.receipt.checksum,
            document.collector_id,
        ):
            raise InvalidMutation("Journal closing receipt differs from its original manifest")
        await self._verify_document(subject, record, opening, document)
        return document

    async def _verify_document(
        self,
        subject: AuthorizationSubject,
        record: EvaluationRunReadRecord,
        opening: EvaluationJournalOpeningDocument,
        document: EvaluationJournalClosingDocument,
    ) -> None:
        anchors = opening_anchors(opening)
        if (
            (document.run_id, document.run_checksum, document.scope, document.opening_artifact)
            != (
                record.snapshot.run_id,
                record.receipt.checksum,
                record.snapshot.scope,
                record.snapshot.journal_opening.artifact
                if record.snapshot.journal_opening
                else None,
            )
            or document.collector_checksum
            != closing_collector_checksum(self._windows, self._store, self._fences)
            or len(document.sources) != len(anchors)
        ):
            raise InvalidMutation(
                "Journal manifest differs from its original Run/source configuration"
            )
        native_parts = [
            await self._archives.read(subject, document.scope, p, EvaluationJournalNativePart)
            for p in document.native_boundaries
        ]
        if any(
            (p.run_id, p.run_checksum) != (document.run_id, document.run_checksum)
            for p in native_parts
        ) or [p.round_number for p in native_parts] != sorted(p.round_number for p in native_parts):
            raise InvalidMutation("Journal native archive parts differ from original rounds")
        original_boundary = EvaluationJournalNativeBoundary(
            run_id=document.run_id,
            run_checksum=document.run_checksum,
            cases=tuple(c for p in native_parts for c in p.cases),
            unstarted_task_ids=document.unstarted_task_ids,
        )
        if document.native_boundary_checksum != journal_native_boundary_checksum(original_boundary):
            raise InvalidMutation("Journal native archive checksum differs from complete cohort")
        for index, reference in enumerate(document.sources):
            source = await self._archives.read(
                subject, document.scope, reference, EvaluationJournalClosingSource
            )
            if (source.collection_id, source.run_id, source.run_checksum, source.opening) != (
                document.collection_id,
                document.run_id,
                document.run_checksum,
                anchors[index],
            ):
                raise InvalidMutation("Journal source archive differs from original opening")
            pages = tuple(
                [
                    await self._read_page(subject, record, document.collection_id, index, number, p)
                    for number, p in enumerate(source.pages)
                ]
            )
            through = validate_source_pages(
                record, opening, document.collection_id, index, pages, source.window_checksum
            )
            if through != (source.document_through, source.publication_through):
                raise InvalidMutation("Journal source head differs from its full archived prefix")
            if (source.admission_seal is not None) != (
                document.admission_boundary == "exclusive_source_sealed"
            ):
                raise InvalidMutation("Admission boundary must cover every original source")
            if source.admission_seal is not None:
                seal = await self._archives.read(
                    subject,
                    document.scope,
                    source.admission_seal,
                    EvaluationJournalFenceObservation,
                )
                validate_admission_seal(
                    record,
                    opening,
                    original_boundary,
                    document.collection_id,
                    index,
                    source,
                    pages,
                    seal,
                )
        current = await self._native.read(
            subject, record, interrupted=bool(document.unstarted_task_ids)
        )
        if journal_native_boundary_checksum(current) != document.native_boundary_checksum:
            raise InvalidMutation("Original native Task cohort changed during journal collection")
        latest = await self._queries._read(subject, record.snapshot.run_id)
        if latest != record:
            raise InvalidMutation("Original Run/assignments changed during journal collection")
        await self._admission.require_current(subject, opening)

    async def _archive_page(
        self,
        subject: AuthorizationSubject,
        record: EvaluationRunReadRecord,
        collection_id: UUID,
        source_index: int,
        page_index: int,
        page: EvaluationJournalClosingPage,
    ) -> JournalArchiveReference:
        raw = page.raw_response.encode("utf-8")
        chunks: list[JournalArchiveReference] = []
        for start in range(0, len(raw), 131072):
            chunk = raw[start : start + 131072]
            number = len(chunks)
            body = EvaluationJournalRawChunk(
                collection_id=collection_id,
                run_id=record.snapshot.run_id,
                run_checksum=record.receipt.checksum,
                source_index=source_index,
                page_index=page_index,
                chunk_index=number,
                checksum=hashlib.sha256(chunk).hexdigest(),
                content_base64=base64.b64encode(chunk).decode(),
            )
            chunks.append(
                await self._archives.upload(
                    subject,
                    record.snapshot.scope,
                    collection_id,
                    f"source-{source_index}-page-{page_index}-raw-{number}",
                    body,
                )
            )
        archived = EvaluationJournalPageArchive(
            collection_id=collection_id,
            run_id=record.snapshot.run_id,
            run_checksum=record.receipt.checksum,
            source_index=source_index,
            page_index=page_index,
            request=page.request,
            raw_checksum=hashlib.sha256(raw).hexdigest(),
            raw_size_bytes=len(raw),
            chunks=tuple(chunks),
            observed_at=page.observed_at,
            gateway_checksum=page.gateway_checksum,
        )
        return await self._archives.upload(
            subject,
            record.snapshot.scope,
            collection_id,
            f"source-{source_index}-page-{page_index}",
            archived,
        )

    async def _read_page(
        self,
        subject: AuthorizationSubject,
        record: EvaluationRunReadRecord,
        collection_id: UUID,
        source_index: int,
        page_index: int,
        reference: JournalArchiveReference,
    ) -> EvaluationJournalClosingPage:
        archived = await self._archives.read(
            subject, record.snapshot.scope, reference, EvaluationJournalPageArchive
        )
        if (
            archived.collection_id,
            archived.run_id,
            archived.run_checksum,
            archived.source_index,
            archived.page_index,
        ) != (
            collection_id,
            record.snapshot.run_id,
            record.receipt.checksum,
            source_index,
            page_index,
        ):
            raise InvalidMutation("Journal page archive belongs to another original source")
        chunks = []
        for number, pin in enumerate(archived.chunks):
            chunk = await self._archives.read(
                subject, record.snapshot.scope, pin, EvaluationJournalRawChunk
            )
            if (
                chunk.collection_id,
                chunk.run_id,
                chunk.run_checksum,
                chunk.source_index,
                chunk.page_index,
                chunk.chunk_index,
            ) != (
                collection_id,
                record.snapshot.run_id,
                record.receipt.checksum,
                source_index,
                page_index,
                number,
            ):
                raise InvalidMutation("Journal raw chunk belongs to another original page")
            if number < len(archived.chunks) - 1 and len(chunk.content) != 131072:
                raise InvalidMutation("Journal raw chunks cannot conceal a truncated page")
            chunks.append(chunk.content)
        raw = b"".join(chunks)
        if (
            len(raw) != archived.raw_size_bytes
            or hashlib.sha256(raw).hexdigest() != archived.raw_checksum
        ):
            raise InvalidMutation("Journal page original byte stream differs from its chunks")
        return EvaluationJournalClosingPage(
            collection_id=collection_id,
            run_id=record.snapshot.run_id,
            run_checksum=record.receipt.checksum,
            request=archived.request,
            raw_response=raw.decode("utf-8"),
            observed_at=archived.observed_at,
            gateway_checksum=archived.gateway_checksum,
        )
