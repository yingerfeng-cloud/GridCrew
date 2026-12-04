"""Read registered sealed native ledgers under current M1 authorization.

The only index is server-created reserved Evidence. No caller path, reduced
expected-member list, uploaded claim, or mutable live process is accepted.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from bisect import bisect_left
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from itertools import accumulate, pairwise
from typing import Annotated, Any, Never, cast
from uuid import UUID

from gridcrew_contracts.assembly import FrozenContract
from gridcrew_contracts.evaluation_native import EvaluationNativeTarget
from gridcrew_contracts.evaluation_privacy_pages import (
    RuntimeArchiveAuthorizationChunk,
    RuntimeCompressedEventPage,
    decode_runtime_page,
    encode_authorization_chunks,
    encode_runtime_pages,
)
from gridcrew_contracts.evaluation_privacy_runtime import (
    NATIVE_METADATA_CHUNK_BYTES,
    NATIVE_METADATA_MAX_BYTES,
    NATIVE_WINDOW_MAX_EVENTS,
    HostPrivacySources,
    RuntimeArchiveIndex,
    RuntimeArchiveReference,
    RuntimeEventPage,
    RuntimeNativeEvent,
    RuntimeNativeMetadataFrame,
    RuntimePrivacyBinding,
    RuntimeWindowManifest,
)
from gridcrew_contracts.json_values import decode_json
from gridcrew_domain.assembly import payload_checksum
from pydantic import Field

from gridcrew_application import AuthorizationDenied, AuthorizationSubject, InvalidMutation
from gridcrew_application.evaluation_history_wire import EvaluationHistoryWire
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_application.evaluation_privacy_sources import compile_run_privacy_plan
from gridcrew_application.evaluation_privacy_witness import (
    ProtectedPrivacyArchiveReader,
    ProtectedPrivacyIndexReader,
)
from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord
from gridcrew_application.policy import AuthorizationSnapshot

# RuntimeEventPage -> events -> event -> payload consumes three M1 JSON levels.
_NATIVE_METADATA_MAX_DEPTH = 21
_INFRASTRUCTURE_SOURCE_KINDS = frozenset(
    {
        "infrastructure_control_object_io",
        "infrastructure_native_observation",
        "infrastructure_byte_verification_basis",
        "infrastructure_stream_report",
        "infrastructure_stream_original",
        "infrastructure_restoration_original",
        "infrastructure_restoration_basis",
    }
)


@dataclass(frozen=True, slots=True)
class SealedNativeEvent:
    kind: str
    purpose: str
    payload: Mapping[str, Any]
    raw: bytes
    producer_instance_id: UUID
    epoch_id: UUID
    sequence: int
    archives: tuple[RuntimeArchiveReference, ...]


class SealedRuntimeSnapshot(FrozenContract):
    binding: RuntimePrivacyBinding
    index_evidence_id: UUID
    index_checksum: str
    manifest: RuntimeWindowManifest
    archives: tuple[RuntimeArchiveReference, ...] = Field(min_length=2, max_length=8192)
    # The page offsets come from the protected bytes. Keep them outside the original v1 digest.
    page_ends: tuple[Annotated[int, Field(strict=True, ge=1)], ...] = Field(
        min_length=1, max_length=8000, exclude=True
    )
    # Exact canonical fragments, not copied caller expected-member assertions.
    events: tuple[RuntimeNativeEvent, ...] = Field(
        min_length=2, max_length=NATIVE_WINDOW_MAX_EVENTS
    )
    archive_proof_json: str
    source_checksum: str


def _runtime_snapshot(values: dict[str, Any]) -> SealedRuntimeSnapshot:
    """Same canonical checksum as v1, without duplicating the entire large event graph."""
    snapshot = SealedRuntimeSnapshot.model_validate({**values, "source_checksum": "0" * 64})
    small = snapshot.model_dump(mode="json", exclude={"events", "source_checksum"})
    digest = hashlib.sha256()

    def emit(value: Any) -> None:
        digest.update(
            json.dumps(
                value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
            ).encode()
        )

    digest.update(b"{")
    for number, key in enumerate(sorted((*small, "events"))):
        if number:
            digest.update(b",")
        emit(key)
        digest.update(b":")
        if key == "events":
            digest.update(b"[")
            for offset, event in enumerate(snapshot.events):
                if offset:
                    digest.update(b",")
                emit(event.model_dump(mode="json"))
            digest.update(b"]")
        else:
            emit(small[key])
    digest.update(b"}")
    return snapshot.model_copy(update={"source_checksum": digest.hexdigest()})


def runtime_binding(record: EvaluationRunReadRecord) -> RuntimePrivacyBinding:
    plan = compile_run_privacy_plan(record.snapshot)
    if plan.window_id is None or plan.witness_verifier_checksum is None:
        raise InvalidMutation("Complete privacy sources require the original frozen v2 window")
    return RuntimePrivacyBinding(
        scope=plan.scope,
        run_id=plan.run_id,
        snapshot_checksum=plan.snapshot_checksum,
        source_plan_checksum=plan.checksum,
        window_id=plan.window_id,
    )


def _native_metadata_bytes(payload: Mapping[str, Any]) -> bytes:
    encoded = json.dumps(
        dict(payload), ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()
    # Byte framing must not relax the M1 graph's original integer-only policy.
    if len(encoded) > NATIVE_METADATA_MAX_BYTES:
        raise ValueError("Native metadata exceeds its bounded complete JSON profile")
    stack: list[Any] = [payload]
    while stack:
        item = stack.pop()
        if isinstance(item, float):
            raise ValueError("Native metadata JSON requires integer numbers")
        if isinstance(item, Mapping):
            stack.extend(item.values())
        elif isinstance(item, (tuple, list)):
            stack.extend(item)
    return encoded


def _frame_native_original(
    binding: RuntimePrivacyBinding,
    producer: UUID,
    epoch: UUID,
    kind: str,
    payload: Mapping[str, Any],
    raw: bytes,
    *,
    previous: str,
    sequence: int,
) -> tuple[RuntimeNativeEvent, ...]:
    """Keep old small records exact; frame only metadata that cannot fit one M1 node."""
    from datetime import UTC, datetime

    from gridcrew_contracts.employee_assembly import assembly_bytes

    if not isinstance(raw, bytes):
        raise InvalidMutation("Native source original requires bytes")
    metadata = _native_metadata_bytes(payload)
    normalized = decode_json(
        metadata,
        max_bytes=NATIVE_METADATA_MAX_BYTES,
        max_depth=_NATIVE_METADATA_MAX_DEPTH,
        max_nodes=2097152,
    )
    if not isinstance(normalized, dict):
        raise InvalidMutation("Native metadata requires its complete original object")
    raw_parts = max(1, (len(raw) + 65535) // 65536)
    full_raw_checksum = hashlib.sha256(raw).hexdigest()
    full_metadata_checksum = hashlib.sha256(metadata).hexdigest()

    def make(part: int, parts: int, framed: bool, prior: str) -> RuntimeNativeEvent:
        chunk = raw[part * 65536 : (part + 1) * 65536]
        values: dict[str, Any] = dict(
            profile="gridcrew.evaluation.owned-native-event.v2"
            if framed
            else "gridcrew.evaluation.owned-native-event.v1",
            binding=binding,
            producer_instance_id=producer,
            epoch_id=epoch,
            sequence=sequence + part,
            previous_checksum=prior,
            observed_at=datetime.now(UTC),
            kind=kind,
            purpose="source_collection" if kind in _INFRASTRUCTURE_SOURCE_KINDS else "business",
            payload={} if framed else normalized,
            part=part,
            parts=parts,
            full_raw_checksum=full_raw_checksum,
            full_raw_bytes=len(raw),
            raw_base64=base64.b64encode(chunk).decode(),
            raw_checksum=hashlib.sha256(chunk).hexdigest(),
            raw_size_bytes=len(chunk),
        )
        if framed:
            piece = metadata[
                part * NATIVE_METADATA_CHUNK_BYTES : (part + 1) * NATIVE_METADATA_CHUNK_BYTES
            ]
            values["metadata_frame"] = RuntimeNativeMetadataFrame(
                full_checksum=full_metadata_checksum,
                full_size_bytes=len(metadata),
                data_base64=base64.b64encode(piece).decode(),
                checksum=hashlib.sha256(piece).hexdigest(),
                size_bytes=len(piece),
            )
        canonical = RuntimeNativeEvent.model_construct(**values).model_dump(
            mode="json", exclude={"checksum"}
        )
        return RuntimeNativeEvent.model_validate(
            {**canonical, "checksum": payload_checksum(canonical)}
        )

    try:
        trial = make(0, raw_parts, False, previous)
        assembly_bytes(RuntimeEventPage(binding=binding, events=(trial,)).model_dump(mode="json"))
        framed = False
    except ValueError:
        framed = True
    count = (
        max(
            raw_parts,
            (len(metadata) + NATIVE_METADATA_CHUNK_BYTES - 1) // NATIVE_METADATA_CHUNK_BYTES,
        )
        if framed
        else raw_parts
    )
    result = []
    for part in range(count):
        event = make(part, count, framed, previous)
        # Both streams are bounded independently, so even the largest combined
        # chunk must fit the existing M1 byte/depth/node/integer profile.
        assembly_bytes(RuntimeEventPage(binding=binding, events=(event,)).model_dump(mode="json"))
        result.append(event)
        previous = event.checksum
    return tuple(result)


def reassemble_native_events(snapshot: SealedRuntimeSnapshot) -> tuple[SealedNativeEvent, ...]:
    """Independently preserve every complete physical native record and byte."""
    rows = snapshot.events
    previous = "0" * 64
    for sequence, row in enumerate(rows, 1):
        row = RuntimeNativeEvent.model_validate(row.model_dump())
        if (
            row.binding != snapshot.binding
            or row.sequence != sequence
            or row.previous_checksum != previous
        ):
            raise InvalidMutation(
                "Sealed native record chain omits, reorders or substitutes an event"
            )
        if (
            row.producer_instance_id not in snapshot.manifest.producer_instances
            or row.purpose == "late_business"
        ):
            raise InvalidMutation(
                "Sealed source contains an unregistered producer or late business data"
            )
        previous = row.checksum
    if (
        previous != snapshot.manifest.business_checksum
        or len(rows) != snapshot.manifest.business_sequence
    ):
        raise InvalidMutation("Sealed native chain differs from its registered complete prefix")
    pages: tuple[RuntimeArchiveReference, ...] = ()
    ends: tuple[int, ...] = ()
    if snapshot.archives:
        indexes = frozenset(snapshot.manifest.indexes)
        pages = tuple(ref for ref in snapshot.archives if ref not in indexes)
        ends = snapshot.page_ends
        if (
            not pages
            or len(ends) != len(pages)
            or ends[-1] != len(rows)
            or any(left >= right for left, right in pairwise(ends))
            or (pages[0], pages[-1]) != (snapshot.manifest.opening, snapshot.manifest.closing)
        ):
            raise InvalidMutation("Native page ranges differ from the complete original pages")
    result = []
    index = 0
    while index < len(rows):
        first = rows[index]
        if first.part != 0 or index + first.parts > len(rows):
            raise InvalidMutation("Sealed source is missing an original physical fragment")
        parts = rows[index : index + first.parts]
        raw = []
        metadata = []
        for number, row in enumerate(parts):
            if (
                row.profile,
                row.part,
                row.parts,
                row.kind,
                row.purpose,
                row.payload,
                row.producer_instance_id,
                row.epoch_id,
                row.full_raw_checksum,
                row.full_raw_bytes,
            ) != (
                first.profile,
                number,
                first.parts,
                first.kind,
                first.purpose,
                first.payload,
                first.producer_instance_id,
                first.epoch_id,
                first.full_raw_checksum,
                first.full_raw_bytes,
            ):
                raise InvalidMutation(
                    "Sealed physical record fragments belong to different originals"
                )
            raw.append(base64.b64decode(row.raw_base64, validate=True))
            if first.metadata_frame is not None:
                frame = row.metadata_frame
                if frame is None or (
                    frame.full_checksum,
                    frame.full_size_bytes,
                ) != (
                    first.metadata_frame.full_checksum,
                    first.metadata_frame.full_size_bytes,
                ):
                    raise InvalidMutation(
                        "Sealed native metadata fragments mix different originals"
                    )
                expected = max(
                    0,
                    min(
                        NATIVE_METADATA_CHUNK_BYTES,
                        frame.full_size_bytes - number * NATIVE_METADATA_CHUNK_BYTES,
                    ),
                )
                if frame.size_bytes != expected or row.raw_size_bytes != max(
                    0, min(65536, row.full_raw_bytes - number * 65536)
                ):
                    raise InvalidMutation("Sealed native metadata/raw fragment sizes differ")
                metadata.append(base64.b64decode(frame.data_base64, validate=True))
        full = b"".join(raw)
        if (
            len(full) != first.full_raw_bytes
            or hashlib.sha256(full).hexdigest() != first.full_raw_checksum
        ):
            raise InvalidMutation("Sealed native original bytes are truncated or differ")
        payload: Mapping[str, Any] = first.payload
        if first.metadata_frame is not None:
            frame = first.metadata_frame
            encoded = b"".join(metadata)
            if (
                first.parts
                != max(
                    1,
                    (frame.full_size_bytes + NATIVE_METADATA_CHUNK_BYTES - 1)
                    // NATIVE_METADATA_CHUNK_BYTES,
                    (first.full_raw_bytes + 65535) // 65536,
                )
                or len(encoded) != frame.full_size_bytes
                or hashlib.sha256(encoded).hexdigest() != frame.full_checksum
            ):
                raise InvalidMutation("Sealed native metadata is truncated, extended or differs")
            decoded = decode_json(
                encoded,
                max_bytes=NATIVE_METADATA_MAX_BYTES,
                max_depth=_NATIVE_METADATA_MAX_DEPTH,
                max_nodes=2097152,
            )
            if not isinstance(decoded, dict) or _native_metadata_bytes(decoded) != encoded:
                raise InvalidMutation("Sealed native metadata is not its canonical original object")
            payload = decoded
        # A physical record may begin and end on different authenticated body pages.
        first_page = bisect_left(ends, first.sequence)
        last_page = bisect_left(ends, first.sequence + first.parts - 1)
        result.append(
            SealedNativeEvent(
                first.kind,
                first.purpose,
                payload,
                full,
                first.producer_instance_id,
                first.epoch_id,
                first.sequence,
                pages[first_page : last_page + 1],
            )
        )
        index += first.parts
    return tuple(result)


@dataclass(slots=True)
class _RuntimeCohort:
    subject: AuthorizationSubject
    record: EvaluationRunReadRecord
    owner: asyncio.Task[Any] | None
    snapshot: SealedRuntimeSnapshot | None
    guard: Callable[[], Awaitable[None]]
    projections: dict[str, Any]

    def require_owner(self, subject: AuthorizationSubject, record: EvaluationRunReadRecord) -> None:
        if (
            self.subject != subject
            or self.record != record
            or self.owner is not asyncio.current_task()
        ):
            raise InvalidMutation("Sealed cohort belongs to another reader, Run or task")


class SealedRuntimeSourceReader:
    def __init__(
        self, index: ProtectedPrivacyIndexReader, archives: ProtectedPrivacyArchiveReader
    ) -> None:
        self._index, self._archives = index, archives
        self._cohort: ContextVar[_RuntimeCohort | None] = ContextVar(
            "sealed_runtime_judgment_cohort", default=None
        )

    @asynccontextmanager
    async def cohort(
        self,
        subject: AuthorizationSubject,
        record: EvaluationRunReadRecord,
        permissions: Callable[[], Awaitable[AuthorizationSnapshot]],
    ) -> AsyncIterator[None]:
        """One internal Run judgment, bracketed by complete original rereads.

        No result escapes this context before the final source/IAM fence. Bytes
        already read under that exact authority may be reused inside the serial
        cohort; current IAM is checked on each reuse. Standalone case/API reads
        keep the ordinary complete reread and never see another request's data.
        """
        if self._cohort.get() is not None:
            raise InvalidMutation("Nested sealed runtime cohorts are not allowed")
        authority = await permissions()

        async def guard() -> None:
            if await permissions() != authority:
                raise AuthorizationDenied("Current IAM changed during source materialization")

        with self._archives.cohort_archives(subject, guard) as archives:
            snapshot = await self.read_run(subject, record)
            before = (snapshot.source_checksum, snapshot.page_ends)
            frame = _RuntimeCohort(subject, record, asyncio.current_task(), snapshot, guard, {})
            del snapshot
            token = self._cohort.set(frame)
            archives.reuse = True
            try:
                yield
            finally:
                self._cohort.reset(token)
                archives.reuse = False
                archives.values.clear()
                frame.snapshot = None
                frame.projections.clear()
            # Do not retain the first large graph while reconstructing the last.
            await guard()
            final = await self.read_run(subject, record)
            if (final.source_checksum, final.page_ends) != before:
                raise InvalidMutation("Sealed sources changed during the complete Run judgment")
            await guard()

    def _projection(
        self, snapshot: SealedRuntimeSnapshot, key: str, compute: Callable[[], Any]
    ) -> Any:
        frame = self._cohort.get()
        if frame is None:
            return compute()
        frame.require_owner(frame.subject, frame.record)
        if frame.snapshot is not snapshot:
            raise InvalidMutation("Derived runtime source belongs to another sealed window")
        if key not in frame.projections:
            frame.projections[key] = compute()
        return frame.projections[key]

    def native_events(self, snapshot: SealedRuntimeSnapshot) -> tuple[SealedNativeEvent, ...]:
        return cast(
            tuple[SealedNativeEvent, ...],
            self._projection(snapshot, "native-events", lambda: reassemble_native_events(snapshot)),
        )

    def _case_coverage(
        self, snapshot: SealedRuntimeSnapshot, record: EvaluationRunReadRecord
    ) -> dict[UUID, str] | None:
        def coverage() -> dict[UUID, str] | None:
            observed = [
                json.loads(event.raw)
                for event in self.native_events(snapshot)
                if event.kind == "infrastructure_native_observation"
                and event.payload.get("phase") == "native_closed"
            ]
            if '"unstarted_task_ids"' not in snapshot.archive_proof_json and not any(
                "unstarted_task_ids" in row for row in observed
            ):
                return None
            proof = json.loads(snapshot.archive_proof_json)
            pending = proof.get("unstarted_task_ids")
            if len(observed) != 1 or not isinstance(pending, list) or not 0 < len(pending) < 180:
                raise InvalidMutation("Interrupted runtime is missing its original coverage")
            row = observed[0]
            original = {k: v for k, v in row.items() if k != "global_running_ids"}
            tasks = sorted(record.receipt.tasks, key=lambda a: (a.round, a.case_id))
            checks = original.get("native_case_checksums")
            if (
                row.get("global_running_ids") != []
                or original.get("run_id") != str(record.snapshot.run_id)
                or original.get("run_checksum") != record.receipt.checksum
                or original.get("source_plan_checksum") != snapshot.binding.source_plan_checksum
                or original.get("unstarted_task_ids") != pending
                or any(not isinstance(i, str) for i in pending)
                or sorted(set(pending)) != pending
                or not set(pending).issubset(str(t.task_id) for t in tasks)
                or not isinstance(checks, list)
                or len(checks) + len(pending) != len(tasks)
                or payload_checksum(original) != proof.get("native_business_source_checksum")
            ):
                raise InvalidMutation(
                    "Interrupted runtime coverage differs from the original capture"
                )
            held = set(pending)
            return dict(
                zip((t.task_id for t in tasks if str(t.task_id) not in held), checks, strict=True)
            )

        return cast(
            dict[UUID, str] | None,
            self._projection(snapshot, "interrupted-native-coverage", coverage),
        )

    async def interrupted_cases(
        self, subject: AuthorizationSubject, record: EvaluationRunReadRecord
    ) -> Mapping[UUID, str]:
        snapshot = await self.read_run(subject, record)
        covered = self._case_coverage(snapshot, record)
        if covered is None:
            raise InvalidMutation(
                "Interrupted collection requires a protected interrupted runtime window"
            )
        return dict(covered)

    def require_case(
        self, snapshot: SealedRuntimeSnapshot, record: EvaluationRunReadRecord, native: Any
    ) -> None:
        covered = self._case_coverage(snapshot, record)
        if covered is not None and covered.get(native.task_id) != native_model_source_checksum(
            native
        ):
            raise InvalidMutation(
                "Task has no matching closed native source in this physical window"
            )

    def decoded_host(self, snapshot: SealedRuntimeSnapshot, decoder: Any) -> Any:
        def decode() -> Any:
            tuples = []
            for event in self.native_events(snapshot):
                payload = dict(event.payload)
                if event.kind in {"process_run_stdout", "process_run_stderr"}:
                    payload.update(
                        epoch_id=str(event.epoch_id),
                        producer_instance_id=str(event.producer_instance_id),
                    )
                tuples.append((event.kind, payload, event.raw))
            return decoder(tuple(tuples))

        return self._projection(snapshot, f"host-decoder-{id(decoder)}", decode)

    async def _read(
        self, subject: AuthorizationSubject, record: EvaluationRunReadRecord
    ) -> SealedRuntimeSnapshot:
        import json

        binding = runtime_binding(record)
        index = await self._index.read(subject, binding, "evaluation_privacy_runtime_window_v1")
        manifest = RuntimeWindowManifest.model_validate(index.verification_details.get("manifest"))
        if manifest.binding != binding or index.checksum != manifest.source_checksum:
            raise InvalidMutation("Registered sealed source manifest differs from the original Run")
        references = []
        rows: list[RuntimeNativeEvent] = []
        page_ends: list[int] = []
        page_keys: set[tuple[UUID, int]] = set()
        for reference in manifest.indexes:
            if reference.scope != binding.scope:
                raise InvalidMutation("Sealed source index belongs to another exact scope")
            current = await self._archives.read(subject, reference)
            original = RuntimeArchiveIndex.model_validate(
                decode_json(current.content, max_bytes=262144, max_depth=32, max_nodes=32768)
            )
            if original.binding != binding:
                raise InvalidMutation("Original sealed index belongs to another Run window")
            references.append(reference)
            for page_ref in original.pages:
                key = (
                    page_ref.reference.artifact.artifact_id,
                    page_ref.reference.artifact.artifact_version,
                )
                if key in page_keys or page_ref.scope != binding.scope or len(page_keys) >= 8000:
                    raise InvalidMutation(
                        "Sealed source page is duplicated, unbounded or outside scope"
                    )
                page_keys.add(key)
            pages = await self._archives.read_many(subject, original.pages)
            for page_ref, current_page in zip(original.pages, pages, strict=True):
                if current_page.reference != page_ref:
                    raise InvalidMutation("Sealed source read returned a different archive page")
                page_binding, page_events = decode_runtime_page(current_page.content)
                if page_binding != binding:
                    raise InvalidMutation(
                        "Original source page substitutes the frozen native binding"
                    )
                references.append(page_ref)
                rows.extend(page_events)
                page_ends.append(len(rows))
                if len(rows) > NATIVE_WINDOW_MAX_EVENTS:
                    raise InvalidMutation("Complete native source event bound exceeded")
        page_refs = tuple(
            r
            for r in references
            if (r.reference.artifact.artifact_id, r.reference.artifact.artifact_version)
            in page_keys
        )
        if not page_refs or (page_refs[0], page_refs[-1]) != (manifest.opening, manifest.closing):
            raise InvalidMutation("Original sealed source opening or closing page is missing")
        proof = index.verification_details.get("archive_proof")
        if not isinstance(proof, dict):
            raise InvalidMutation("Original finite archive operation/IAM proof is unavailable")
        values: dict[str, Any] = dict(
            binding=binding,
            index_evidence_id=index.id,
            index_checksum=index.checksum,
            manifest=manifest,
            archives=tuple(references),
            page_ends=tuple(page_ends),
            events=tuple(rows),
            archive_proof_json=json.dumps(
                proof, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            ),
        )
        snapshot = _runtime_snapshot(values)
        # The production verifier below checks actual waitpid/outer EOF and each
        # host/source face. A readable hash chain alone never establishes closure.
        verify_sealed_runtime(snapshot, record)
        if (
            await self._index.read(subject, binding, "evaluation_privacy_runtime_window_v1")
            != index
        ):
            raise InvalidMutation(
                "Sealed source index/current read authority changed after original I/O"
            )
        return snapshot

    async def read_run(
        self, subject: AuthorizationSubject, record: EvaluationRunReadRecord
    ) -> SealedRuntimeSnapshot:
        frame = self._cohort.get()
        if frame is not None:
            frame.require_owner(subject, record)
            await frame.guard()
            assert frame.snapshot is not None
            return frame.snapshot
        # Retain the exact canonical digest rather than two simultaneous copies
        # of a large window. _read validates every source and original chain on
        # each pass; the digest includes every event, archive and authority byte.
        first = await self._read(subject, record)
        before = (first.source_checksum, first.page_ends)
        del first
        after = await self._read(subject, record)
        if (after.source_checksum, after.page_ends) != before:
            raise InvalidMutation(
                "Sealed original M1/index/permissions changed during complete reread"
            )
        return after


def verify_sealed_runtime(snapshot: SealedRuntimeSnapshot, record: EvaluationRunReadRecord) -> None:
    """Check the fixed roster and actual producer closure, not completeness booleans.

    The process_seal records are issued by the code-pinned parent sealing entry
    after replay_process_eof and its real waitpid/tail reads. Whole-epoch startup
    bytes remain private there; only their fingerprints and Run bytes enter M1.
    """
    if snapshot.binding != runtime_binding(record):
        raise InvalidMutation("Sealed runtime is not the original Run binding")
    verify_native_window(
        snapshot.binding, reassemble_native_events(snapshot), snapshot.manifest.producer_instances
    )


def verify_native_window(
    binding: RuntimePrivacyBinding,
    events: tuple[SealedNativeEvent, ...],
    producer_instances: tuple[UUID, ...],
) -> None:
    """Pure validation before any archive mutation; repeated on protected read."""
    import os

    openings = [e for e in events if e.kind == "sealed_runtime_opening"]
    closings = [e for e in events if e.kind == "sealed_runtime_closing"]
    if (
        len(openings) != 1
        or len(closings) != 1
        or events[0] != openings[0]
        or events[-1] != closings[0]
    ):
        raise InvalidMutation("Exactly one original sealed Run opening/closing is required")
    opening, closing = openings[0].payload, closings[0].payload
    roster = opening.get("processes")
    if not isinstance(roster, list) or not 4 <= len(roster) <= 32:
        raise InvalidMutation("Sealed privacy requires the complete fixed process roster")
    roles = [r.get("role") for r in roster if isinstance(r, dict)]
    if len(roles) != len(roster) or not {"api", "agent", "tool", "artifact"} <= set(roles):
        raise InvalidMutation("A formal sealed runtime cannot omit an application role")
    if closing.get("roster_checksum") != payload_checksum(roster):
        raise InvalidMutation("Final native roster differs from the original fixed process set")
    if opening.get("binding") != binding.model_dump(mode="json"):
        raise InvalidMutation("Producer opening belongs to another exact frozen Run")
    expected = set()
    for item in roster:
        producer, epoch = UUID(item["producer_instance_id"]), UUID(item["epoch_id"])
        if (producer, epoch) in expected:
            raise InvalidMutation("A source process epoch was registered more than once")
        expected.add((producer, epoch))
        seals = [
            e
            for e in events
            if e.kind == "process_seal"
            and (e.producer_instance_id, e.epoch_id) == (producer, epoch)
        ]
        if len(seals) != 1:
            raise InvalidMutation("Every original process requires its single actual native seal")
        seal = seals[0].payload
        identity = item.get("identity")
        if not isinstance(identity, dict) or seal.get("identity") != identity:
            raise InvalidMutation("Parent seal substituted the original PID/start/UID/argv")
        for key in ("pid", "ppid", "uid"):
            if type(identity.get(key)) is not int or identity[key] < (0 if key == "uid" else 1):
                raise InvalidMutation("Actual native process identity is incomplete")
        if (
            not identity.get("native_started")
            or not identity.get("orig_argv")
            or not identity.get("ps_sha256")
        ):
            raise InvalidMutation("Actual native process start/argv original is required")
        wait = seal.get("parent_waitpid")
        if not isinstance(wait, dict) or (wait.get("pid"), wait.get("parent_pid")) != (
            identity["pid"],
            identity["ppid"],
        ):
            raise InvalidMutation("Original parent's actual terminal waitpid is unavailable")
        status = wait.get("wait_status")
        if (
            type(status) is not int
            or not 0 <= status <= 65535
            or not (os.WIFEXITED(status) or os.WIFSIGNALED(status))
        ):
            raise InvalidMutation("A JSON stop flag cannot replace a native terminal wait status")
        if wait.get("gaps") or seal.get("gaps"):
            raise InvalidMutation(
                "Native process exit or complete output source has missing observations"
            )
        if not wait.get("original_checksum") or not seal.get("private_originals_checksum"):
            raise InvalidMutation("Native parent/whole-epoch source fingerprints are unavailable")
        for stream in ("stdout", "stderr"):
            bodies = [
                e
                for e in events
                if e.kind == "process_run_" + stream
                and (e.producer_instance_id, e.epoch_id) == (producer, epoch)
            ]
            descriptor = seal.get("streams", {}).get(stream)
            if len(bodies) != 1 or not isinstance(descriptor, dict):
                raise InvalidMutation("Each original native stream needs its complete Run body")
            raw = bodies[0].raw
            if len(raw) != descriptor.get("run_bytes") or hashlib.sha256(
                raw
            ).hexdigest() != descriptor.get("run_sha256"):
                raise InvalidMutation("Run output bytes differ from the sealed physical stream")
            if not descriptor.get("capture_eof_at") or not descriptor.get("parent_eof_at"):
                raise InvalidMutation("Inner FD EOF does not establish whole-process EOF")
            tail = descriptor.get("parent_tail_bytes")
            if (
                type(tail) is not int
                or tail < 0
                or tail > len(raw)
                or descriptor.get("tail_included_bytes") != tail
            ):
                raise InvalidMutation("Output after FD restoration was discarded or not associated")
    observed = {(e.producer_instance_id, e.epoch_id) for e in events if e.kind == "process_seal"}
    if observed != expected or set(producer_instances) != {p for p, _ in expected}:
        raise InvalidMutation("Original process inventory has an omitted or unregistered epoch")
    # Independent infrastructure/source inventories are required even when an
    # original runtime does not use an optional service. Missing is not NA.
    inventory = opening.get("infrastructure_inventory")
    if (
        not isinstance(inventory, dict)
        or not {
            "temporal",
            "postgresql",
            "s3",
            "oidc",
            "sources",
            "telemetry_receiver",
            "dispatchers",
        }
        <= inventory.keys()
    ):
        raise InvalidMutation("Complete source/infrastructure inventory is unavailable")
    for _face, value in inventory.items():
        if not isinstance(value, dict) or not value.get("original_checksums"):
            raise InvalidMutation(
                "Infrastructure exclusion requires independently captured original basis"
            )
        if value.get("coverage") in {
            "inventory_only",
            "native_resources_schema_identity_inventory_only",
        }:
            raise InvalidMutation(
                "Infrastructure output boundary is unverified by resource inventory alone"
            )
        if value.get("disposition") not in {"captured", "outside_run_data_path_proven"}:
            raise InvalidMutation("Unclassified infrastructure cannot be silently excluded")
    if any(
        value.get("coverage") == "native_closed_container_output_v1" for value in inventory.values()
    ) or any(e.kind.startswith("infrastructure_stream_") for e in events):
        _verify_closed_infrastructure_originals(binding, events, inventory)
    verify_native_http_roster(binding, events, roster)


def _verify_closed_infrastructure_originals(
    binding: RuntimePrivacyBinding,
    events: tuple[SealedNativeEvent, ...],
    inventory: Mapping[str, Any],
) -> None:
    """Check the recorded byte coverage on write and protected read, never privacy.

    The owned Worker additionally requires its nonserializable same-Run native
    restoration capability before this encoder is reachable. The host decoder
    independently checks native stream originals and their log semantics.
    """
    basis = [e for e in events if e.kind == "infrastructure_byte_verification_basis"]
    restored = [e for e in events if e.kind == "infrastructure_restoration_basis"]
    expected = binding.model_dump(mode="json")
    if (
        len(basis) != 1
        or len(restored) != 1
        or basis[0].payload.get("binding") != expected
        or restored[0].payload.get("binding") != expected
        or restored[0].payload.get("profile") != "gridcrew.infrastructure-restoration.v1"
    ):
        raise InvalidMutation("Original same-Run infrastructure/restoration sources required")
    files: dict[str, bytes] = {}
    outputs: dict[tuple[str, str], SealedNativeEvent] = {}
    services = {
        "temporal": "temporal",
        "postgresql": "postgres",
        "oidc": "keycloak",
        "s3": "seaweedfs",
    }
    for event in events:
        if event.kind == "infrastructure_container_output":
            key = (str(event.payload.get("service")), str(event.payload.get("stream")))
            if (
                key in outputs
                or event.payload.get("raw_sha256") != hashlib.sha256(event.raw).hexdigest()
            ):
                raise InvalidMutation("Original infrastructure output duplicated or changed")
            outputs[key] = event
        name = None
        if event.kind == "infrastructure_stream_report":
            name = "capture-" + str(event.payload.get("service")) + "/result.json"
        elif event.kind == "infrastructure_stream_original":
            name = (
                "capture-"
                + str(event.payload.get("service"))
                + "/"
                + str(event.payload.get("source_name"))
            )
        elif event.kind == "infrastructure_restoration_original":
            name = str(event.payload.get("source_name"))
        if name is not None:
            if name in files:
                raise InvalidMutation("Original infrastructure source member duplicated")
            files[name] = event.raw
    if set(outputs) != {(s, stream) for s in services.values() for stream in ("stdout", "stderr")}:
        raise InvalidMutation("Exactly eight original infrastructure output streams required")
    checksums = restored[0].payload.get("original_checksums")
    if (
        not isinstance(checksums, dict)
        or checksums != {name: hashlib.sha256(raw).hexdigest() for name, raw in files.items()}
        or files.get("source-binding.json") != restored[0].raw
        or basis[0].payload.get("resource_proof_sha256") != hashlib.sha256(basis[0].raw).hexdigest()
    ):
        raise InvalidMutation("Complete original restoration source inventory differs")
    for face, service in services.items():
        entry = inventory.get(face)
        if (
            not isinstance(entry, dict)
            or entry.get("coverage") != "native_closed_container_output_v1"
            or entry.get("container_service") != service
            or any(
                hashlib.sha256(outputs[service, stream].raw).hexdigest()
                not in entry.get("original_checksums", ())
                for stream in ("stdout", "stderr")
            )
        ):
            raise InvalidMutation(
                "Infrastructure inventory cannot substitute complete output bytes"
            )


def verify_native_http_roster(
    binding: RuntimePrivacyBinding, events: tuple[SealedNativeEvent, ...], roster: list[Any]
) -> None:
    """A complete native HTTP ledger cannot disappear with all its own counters.

    The independent parent roster identifies every actual Worker/source epoch;
    each of those processes owns one explicitly installed native outlet window.
    API response/IAM originals retain their separate ASGI verifier.
    """
    required = {
        "agent": {"worker_health"},
        "tool": {"worker_health"},
        "artifact": {"worker_health"},
        "source": {"synthetic_documents", "synthetic_publication"},
    }
    expected: set[tuple[UUID, UUID]] = set()
    for item in roster:
        if item["role"] not in required:
            continue
        owner = UUID(item["producer_instance_id"]), UUID(item["epoch_id"])
        expected.add(owner)
        selected = [
            event
            for event in events
            if event.kind.startswith("native_http_")
            and (event.producer_instance_id, event.epoch_id) == owner
        ]
        starts = [event for event in selected if event.kind == "native_http_opening"]
        ends = [event for event in selected if event.kind == "native_http_closing"]
        if len(starts) != 1 or len(ends) != 1:
            raise InvalidMutation(
                "Every Worker/source epoch requires its native HTTP outlet originals"
            )
        source = starts[0].payload
        native_binding = item.get("binding", {})
        if (
            source.get("epoch") != str(owner[1])
            or source.get("profile") not in required[item["role"]]
            or source.get("run_id") != str(binding.run_id)
            or source.get("plan_checksum") != binding.source_plan_checksum
            or source.get("scope_checksum")
            != payload_checksum(binding.scope.model_dump(mode="json"))
            or source.get("source_checksum") != native_binding.get("source_checksum")
            or source.get("descriptor_checksum") != native_binding.get("descriptor_checksum")
        ):
            raise InvalidMutation("Native HTTP outlet differs from its actual parent-owned process")
        if any(event.payload.get("epoch") != str(owner[1]) for event in selected):
            raise InvalidMutation("Native HTTP outlet substituted another process epoch")
    actual = {
        (event.producer_instance_id, event.epoch_id)
        for event in events
        if event.kind.startswith("native_http_")
    }
    if actual != expected:
        raise InvalidMutation("Native HTTP outlet inventory differs from the fixed process roster")


_SEALED_ISSUER = object()


class SealedIndexRegistration:
    """In-process result of original producer replay and normal M1 upload/readback."""

    __slots__ = ("_issuer", "_manifest", "_proof")

    def __init__(
        self, issuer: object, manifest: RuntimeWindowManifest, proof: dict[str, Any]
    ) -> None:
        if issuer is not _SEALED_ISSUER:
            raise TypeError("Actual sealed M1 producer entry required")
        self._issuer, self._manifest, self._proof = issuer, manifest, proof

    def __reduce__(self) -> Never:
        raise TypeError("Source registration cannot be deserialized")


def validate_sealed_registration(value: object) -> tuple[RuntimeWindowManifest, dict[str, object]]:
    if type(value) is not SealedIndexRegistration or value._issuer is not _SEALED_ISSUER:
        raise InvalidMutation("A user upload or JSON cannot register native source provenance")
    manifest = RuntimeWindowManifest.model_validate(value._manifest.model_dump())
    proof = dict(value._proof)
    body = {k: v for k, v in proof.items() if k != "checksum"}
    if (
        proof.get("checksum") != payload_checksum(body)
        or body.get("binding") != manifest.binding.model_dump(mode="json")
        or body.get("manifest_checksum") != manifest.source_checksum
    ):
        raise InvalidMutation("Original archive authority proof differs from its native manifest")
    if proof.get("profile") == "gridcrew.evaluation.runtime-archive-authorizations.v2":
        chunks = proof.get("archive_authorization_chunks")
        references = proof.get("archived_originals")
        if not isinstance(chunks, list) or not 1 <= len(chunks) <= 8192:
            raise InvalidMutation("Complete bounded original archive authority chunks required")
        segments: list[dict[str, Any]] = []
        for chunk in chunks:
            segments.extend(
                RuntimeArchiveAuthorizationChunk.model_validate(chunk).original_segments()
            )
            if len(segments) > 8192:
                raise InvalidMutation("Original archive authority segment bound exceeded")
        if not isinstance(references, list) or not 2 <= len(segments) == len(references) <= 8192:
            raise InvalidMutation("Every archived node requires its complete authority segment")
        for segment, reference in zip(segments, references, strict=True):
            if not isinstance(segment, dict) or segment.get("reference") != reference:
                raise InvalidMutation("Archive authority segment substituted its original node")
    return manifest, proof


async def archive_sealed_runtime(
    subject: AuthorizationSubject,
    record: EvaluationRunReadRecord,
    originals: tuple[tuple[UUID, UUID, str, Mapping[str, Any], bytes], ...],
    archives: Any,
    *,
    native_business_closure: Any,
) -> SealedIndexRegistration:
    """Actual encoder for the existing native producer `(kind,metadata,raw)` records.

    The Worker accounts for all 180 assignments and the parent's owned exit/tail.
    A stopped window also carries the exact Tasks that never started.
    It has no public route and does not accept a caller path/complete flag.
    """
    from uuid import uuid5

    from gridcrew_application.authorization_capture import observe_authorizations

    binding = runtime_binding(record)
    # The concrete Worker guard returns no bool/JSON and exposes its original
    # typed receipt only after real native reads, before this archive operation.
    native_business_closure = validate_native_business_closure(record, native_business_closure)
    if not 2 <= len(originals) <= NATIVE_WINDOW_MAX_EVENTS:
        raise InvalidMutation("Bounded complete native source records required")
    if native_business_closure.unstarted_task_ids:
        coverage = [
            decode_json(raw, max_bytes=65536)
            for _, _, kind, metadata, raw in originals
            if kind == "infrastructure_native_observation"
            and metadata.get("phase") == "native_closed"
        ]
        expected = {**native_business_closure.source_identity(), "global_running_ids": []}
        if len(coverage) != 1 or payload_checksum(coverage[0]) != payload_checksum(expected):
            raise InvalidMutation("Interrupted source archive requires its drained native coverage")
    rows: list[RuntimeNativeEvent] = []
    previous = "0" * 64
    for producer, epoch, kind, payload, raw in originals:
        fragments = _frame_native_original(
            binding,
            producer,
            epoch,
            kind,
            payload,
            raw,
            previous=previous,
            sequence=len(rows) + 1,
        )
        rows.extend(fragments)
        if len(rows) > NATIVE_WINDOW_MAX_EVENTS:
            raise InvalidMutation("Complete fragmented native source event bound exceeded")
        previous = fragments[-1].checksum
    # Validate the native closure before the first M1 upload. Encoding or a
    # later archive failure must not disguise a known invalid source roster.
    native_events = tuple(
        SealedNativeEvent(
            kind,
            "source_collection" if kind in _INFRASTRUCTURE_SOURCE_KINDS else "business",
            payload,
            raw,
            producer,
            epoch,
            number,
            (),
        )
        for number, (producer, epoch, kind, payload, raw) in enumerate(originals, 1)
    )
    verify_native_window(
        binding, native_events, tuple(sorted({r.producer_instance_id for r in rows}))
    )
    # Finish pure bounded framing before the first upload; preserve each record.
    pages = tuple(encode_runtime_pages(binding, rows))
    if len(pages) > 8000:
        raise InvalidMutation("Complete native source page bound exceeded")
    references = []
    index_refs = []
    authorizations = []
    authority_chunks: list[RuntimeArchiveAuthorizationChunk] = []

    def retain_authorizations(actual: Any, reference: RuntimeArchiveReference) -> None:
        envelope = actual.envelope()
        if envelope is None or actual.unavailable_codes:
            raise InvalidMutation("Original source archive current IAM observations are incomplete")
        authorizations.append(
            {
                "reference": reference.model_dump(mode="json"),
                "authorizations": envelope.model_dump(mode="json"),
            }
        )
        if len(authorizations) == 32:
            authority_chunks.extend(encode_authorization_chunks(authorizations))
            authorizations.clear()

    # Each M1 node retains all its actual checks. A whole large window cannot
    # fit one model-call-sized authorization envelope; no check is summarized.
    for number, page in enumerate(pages):
        with observe_authorizations(max_checks=2048) as actual:
            key = uuid5(
                binding.window_id,
                f"sealed-native-page:{number}:{payload_checksum(page.model_dump(mode='json'))}",
            )
            ref = await archives.upload(subject, binding.scope, key, "native-page", page)
            if await archives.read(subject, binding.scope, ref, RuntimeCompressedEventPage) != page:
                raise InvalidMutation("Actual sealed M1 page readback differs")
            references.append(
                RuntimeArchiveReference(
                    reference=ref,
                    scope=binding.scope,
                    captured_at=rows[-1].observed_at,
                    producer_instance_id=rows[0].producer_instance_id,
                )
            )
        retain_authorizations(actual, references[-1])
    for number in range(0, len(references), 128):
        with observe_authorizations(max_checks=2048) as actual:
            page_index = RuntimeArchiveIndex(
                binding=binding, pages=tuple(references[number : number + 128])
            )
            key = uuid5(
                binding.window_id,
                f"sealed-native-index:{number}:{payload_checksum(page_index.model_dump(mode='json'))}",
            )
            ref = await archives.upload(subject, binding.scope, key, "native-index", page_index)
            if await archives.read(subject, binding.scope, ref, RuntimeArchiveIndex) != page_index:
                raise InvalidMutation("Actual sealed M1 index readback differs")
            index_refs.append(
                RuntimeArchiveReference(
                    reference=ref,
                    scope=binding.scope,
                    captured_at=rows[-1].observed_at,
                    producer_instance_id=rows[0].producer_instance_id,
                )
            )
        retain_authorizations(actual, index_refs[-1])
    body = dict(
        profile="gridcrew.evaluation.runtime-window-manifest.v1",
        binding=binding.model_dump(mode="json"),
        producer_instances=[str(p) for p in sorted({r.producer_instance_id for r in rows})],
        opening=references[0].model_dump(mode="json"),
        closing=references[-1].model_dump(mode="json"),
        indexes=[r.model_dump(mode="json") for r in index_refs],
        business_sequence=len(rows),
        business_checksum=previous,
    )
    manifest = RuntimeWindowManifest.model_validate(
        {**body, "source_checksum": payload_checksum(body)}
    )
    authority_chunks.extend(encode_authorization_chunks(authorizations))
    proof_body = dict(
        profile="gridcrew.evaluation.runtime-archive-authorizations.v2",
        binding=binding.model_dump(mode="json"),
        manifest_checksum=manifest.source_checksum,
        archive_authorization_chunks=[chunk.model_dump(mode="json") for chunk in authority_chunks],
        archived_originals=[r.model_dump(mode="json") for r in (*references, *index_refs)],
        native_business_source_checksum=payload_checksum(native_business_closure.source_identity()),
    )
    if native_business_closure.unstarted_task_ids:
        proof_body["unstarted_task_ids"] = [
            str(i) for i in native_business_closure.unstarted_task_ids
        ]
    proof = {**proof_body, "checksum": payload_checksum(proof_body)}
    values = dict(
        binding=binding,
        index_evidence_id=uuid5(binding.window_id, "native-runtime-index"),
        index_checksum=manifest.source_checksum,
        manifest=manifest,
        archives=tuple((*references, *index_refs)),
        page_ends=tuple(accumulate(page.event_count for page in pages)),
        events=tuple(rows),
        archive_proof_json=__import__("json").dumps(proof, sort_keys=True),
    )
    verify_sealed_runtime(_runtime_snapshot(values), record)
    return SealedIndexRegistration(_SEALED_ISSUER, manifest, proof)


_NATIVE_ISSUER = object()


class NativeBusinessClosure:
    """Non-serializable result issued by the concrete Worker native-read adapter."""

    __slots__ = (
        "_issuer",
        "_source_checksum",
        "namespace",
        "native_case_checksums",
        "run_checksum",
        "run_id",
        "source_plan_checksum",
        "unstarted_task_ids",
    )

    def __init__(
        self,
        issuer: object,
        run_id: UUID,
        run_checksum: str,
        source_plan_checksum: str,
        namespace: str,
        native_case_checksums: tuple[str, ...],
        unstarted_task_ids: tuple[UUID, ...] = (),
    ) -> None:
        if (
            issuer is not _NATIVE_ISSUER
            or not native_case_checksums
            or (len(native_case_checksums) + len(unstarted_task_ids) != 180)
        ):
            raise TypeError("Every original assignment requires a native observation")
        self._issuer, self.run_id, self.run_checksum, self.source_plan_checksum = (
            issuer,
            run_id,
            run_checksum,
            source_plan_checksum,
        )
        self.namespace, self.native_case_checksums = namespace, native_case_checksums
        self.unstarted_task_ids = unstarted_task_ids
        self._source_checksum = payload_checksum(self.source_identity())

    def source_identity(self) -> dict[str, Any]:
        identity: dict[str, Any] = {
            "run_id": str(self.run_id),
            "run_checksum": self.run_checksum,
            "source_plan_checksum": self.source_plan_checksum,
            "namespace": self.namespace,
            "native_case_checksums": self.native_case_checksums,
        }
        if self.unstarted_task_ids:
            identity["unstarted_task_ids"] = [str(i) for i in self.unstarted_task_ids]
        return identity

    def __reduce__(self) -> Never:
        raise TypeError("Native business closure is not a caller DTO")


def validate_native_business_closure(
    record: EvaluationRunReadRecord, value: object
) -> NativeBusinessClosure:
    """The same issuer/Run/180 proof is required before stopping or archiving.

    A same-type shell or a modified receipt must never stop live business
    processes merely because a later archive would reject it.
    """
    binding = runtime_binding(record)
    if (
        type(value) is not NativeBusinessClosure
        or getattr(value, "_issuer", None) is not _NATIVE_ISSUER
        or (
            getattr(value, "run_id", None),
            getattr(value, "run_checksum", None),
            getattr(value, "source_plan_checksum", None),
        )
        != (record.snapshot.run_id, record.receipt.checksum, binding.source_plan_checksum)
    ):
        raise InvalidMutation("Actual original native business closure required")
    checks = getattr(value, "native_case_checksums", None)
    unstarted = getattr(value, "unstarted_task_ids", None)
    namespace = getattr(value, "namespace", None)
    if (
        not isinstance(checks, tuple)
        or not checks
        or not isinstance(unstarted, tuple)
        or len(checks) + len(unstarted) != 180
        or any(not isinstance(i, UUID) for i in unstarted)
        or tuple(sorted(set(unstarted))) != unstarted
        or (unstarted and not set(unstarted).issubset(t.task_id for t in record.receipt.tasks))
        or any(
            not isinstance(check, str) or len(check) != 64 or set(check) - set("0123456789abcdef")
            for check in checks
        )
        or not isinstance(namespace, str)
        or not 1 <= len(namespace) <= 255
        or any(ord(char) < 32 for char in namespace)
        or getattr(value, "_source_checksum", None) != payload_checksum(value.source_identity())
    ):
        raise InvalidMutation("All 180 assignments require original native coverage and namespace")
    if unstarted:
        opening = record.snapshot.privacy_opening
        if (
            opening is None
            or (opening.run_id, opening.scope, opening.window_id, opening.plan_checksum)
            != (binding.run_id, binding.scope, binding.window_id, binding.source_plan_checksum)
            or opening.captured_at > record.receipt.created_at
        ):
            raise InvalidMutation(
                "Interrupted native closure differs from the registered pre-dispatch opening"
            )
    return value


def _issue_native_business_closure(
    record: EvaluationRunReadRecord,
    namespace: str,
    checks: tuple[str, ...],
    *,
    unstarted: tuple[UUID, ...] = (),
) -> NativeBusinessClosure:
    plan = compile_run_privacy_plan(record.snapshot)
    return NativeBusinessClosure(
        _NATIVE_ISSUER,
        record.snapshot.run_id,
        record.receipt.checksum,
        plan.checksum,
        namespace,
        checks,
        unstarted,
    )


def _has_verified_public_http_response(report: Any) -> bool:
    return (
        not report.unavailable_codes
        and not report.violations
        and any(
            member.face == "read_exports"
            and member.native_identity.get("kind") == "public_fixed_response"
            for member in report.members
        )
    )


def _execution_traceparents(
    spans: tuple[Mapping[str, Any], ...],
    trace_owners: dict[str, set[str]],
    target: EvaluationNativeTarget,
    *,
    require_workflow: bool = False,
) -> tuple[str, ...]:
    """On a shared trace, use the published span's own Task or SDK Workflow identity."""
    task = str(target.task_id)
    matched = set()
    for span in spans:
        parent = str(span["traceparent"])
        owners = trace_owners[parent[3:35]]
        direct = span.get("task_ids", ())
        if task not in owners or (direct and set(direct) != {task}):
            continue
        if require_workflow and span.get("temporalWorkflowID") != target.workflow_id:
            continue
        if (
            span.get("temporalWorkflowID", target.workflow_id) != target.workflow_id
            or span.get("temporalRunID", target.run_id) != target.run_id
            or span.get("temporalNamespace", target.namespace) != target.namespace
        ):
            continue
        if len(owners) == 1 or direct or "temporalWorkflowID" in span:
            matched.add(parent)
    return tuple(sorted(matched))


class SealedPrivacySupplementReader:
    """Concrete protected-source composition used by both API and Evaluation Worker.

    The host decoder is the code-pinned pure observability function. It receives
    only the reconstructed server-selected originals, never a caller local path.
    """

    def __init__(
        self,
        sealed: SealedRuntimeSourceReader,
        queries: Any,
        native: Any,
        contents: Any,
        artifacts: Any,
        host_decoder: Any,
        *,
        wire: EvaluationHistoryWire,
        environment: str,
        deliveries: Any = None,
    ) -> None:
        self._sealed, self._queries, self._native, self._contents = (
            sealed,
            queries,
            native,
            contents,
        )
        self._artifacts, self._host_decoder, self._environment = (
            artifacts,
            host_decoder,
            environment,
        )
        self._deliveries = deliveries
        self._wire = wire

    async def history_runtime_sources(self, subject: AuthorizationSubject, native: Any) -> Any:
        from gridcrew_contracts.evaluation_history_member_claims import (
            HistoryRuntimeMemberSources,
            HistoryTaskStart,
            HistoryWorkerPoller,
        )

        from gridcrew_application.evaluation_history_boundaries import history_boundary_violation
        from gridcrew_application.evaluation_history_member_sources import _owners
        from gridcrew_application.evaluation_history_pollers import registered_pollers
        from gridcrew_application.evaluation_history_task_starts import persisted_task_start

        record = await self._queries._read(subject, native.run_id)
        if record.snapshot.rules.privacy_witness_verifier_checksum is None:
            return ()  # Historical missing originals are never filled retroactively.
        if record.receipt.checksum != native.run_checksum or native.task_id not in {
            a.task_id for a in record.receipt.tasks
        }:
            raise InvalidMutation("Runtime member sources belong to another original native Task")
        snapshot = await self._sealed.read_run(subject, record)
        self._sealed.require_case(snapshot, record, native)
        events = self._sealed.native_events(snapshot)
        opening = next(event.payload for event in events if event.kind == "sealed_runtime_opening")
        roster = {
            (UUID(item["producer_instance_id"]), UUID(item["epoch_id"])): item
            for item in opening["processes"]
        }
        clients = []
        client_by_producer: dict[UUID, set[tuple[str, str]]] = {}
        for event in events:
            if event.kind != "runtime_native_client":
                continue
            item = roster.get((event.producer_instance_id, event.epoch_id))
            payload = event.payload
            if item is None or (payload.get("process_pid"), payload.get("process_uid")) != (
                item["identity"]["pid"],
                item["identity"]["uid"],
            ):
                raise InvalidMutation("Connected SDK client source has another native producer")
            identity, namespace = payload.get("identity"), payload.get("namespace")
            if (
                not isinstance(identity, str)
                or not identity
                or len(identity) > 512
                or not isinstance(namespace, str)
                or not namespace
            ):
                raise InvalidMutation("Original connected SDK identity is unavailable")
            clients.append((namespace, identity, item["role"], payload_checksum(dict(payload))))
            client_by_producer.setdefault(event.producer_instance_id, set()).add(
                (namespace, identity)
            )
        poller_events = [event for event in events if event.kind == "runtime_native_pollers"]
        pollers: dict[tuple[str, str, str, str], HistoryWorkerPoller] = {}
        for event in poller_events:
            item = roster.get((event.producer_instance_id, event.epoch_id))
            meta = event.payload
            namespace = meta.get("namespace")
            if (
                item is None
                or item["role"] != "api"
                or event.purpose != "business"
                or meta.get("run_id") != str(native.run_id)
                or namespace not in {ns for ns, _id, role, _sha in clients if role == "api"}
            ):
                raise InvalidMutation("Native queue response belongs to another registration")
            workers = {
                identity
                for ns, identity, role, _sha in clients
                if ns == namespace and role in {"agent", "tool", "artifact"}
            }
            for binding in registered_pollers(meta, event.raw, workers=workers, wire=self._wire):
                key = (namespace, binding.task_queue, binding.queue_type, binding.identity)
                if key in pollers and pollers[key] != binding:
                    raise InvalidMutation("Registered worker has ambiguous native build stamps")
                pollers[key] = binding
        starts: dict[tuple[str, str, str], list[HistoryTaskStart]] = {}
        history_boundary_violation(native)
        history_owners, _incomplete = _owners(native)
        targets = {
            (r.target.namespace, r.target.workflow_id, r.target.run_id) for r in history_owners
        }
        task_ids = {str(a.task_id) for a in record.receipt.tasks}
        for event in events:
            if event.kind != "runtime_native_task_start":
                continue
            meta = event.payload
            item = roster.get((event.producer_instance_id, event.epoch_id))
            client = (meta.get("namespace"), meta.get("worker"))
            if (
                item is None
                or item["role"] not in {"agent", "tool", "artifact"}
                or event.purpose != "business"
                or meta.get("run_id") != str(native.run_id)
                or meta.get("task_id") not in task_ids
                or (meta.get("kind") == "workflow" and item["role"] != "agent")
                or client not in client_by_producer.get(event.producer_instance_id, set())
            ):
                raise InvalidMutation(
                    "Pending task source belongs to another worker or registration"
                )
            if meta["task_id"] != str(native.task_id):
                continue
            execution = (meta["namespace"], meta["workflow_id"], meta["native_run_id"])
            if execution not in targets:
                raise InvalidMutation("Pending task source belongs to another native execution")
            starts.setdefault(execution, []).append(persisted_task_start(meta, event.raw))
        report = self._sealed.decoded_host(snapshot, self._host_decoder)
        exported = report.verified_traceparents
        trace_owners: dict[str, set[str]] = {}
        for span in exported:
            owners = set(span.get("task_ids", ()))
            if not owners <= task_ids:
                raise InvalidMutation("Published runtime trace belongs to a foreign original Task")
            trace_owners.setdefault(str(span["traceparent"])[3:35], set()).update(owners)
        result = []
        for owner in history_owners:
            target = owner.target
            namespace = target.namespace
            known = [item for item in clients if item[0] == namespace]
            if not known:
                continue
            parents = _execution_traceparents(
                exported,
                trace_owners,
                target,
                require_workflow=owner.workflow_type == "HumanApprovalWorkflow",
            )
            native_pollers = tuple(pollers[k] for k in sorted(pollers) if k[0] == namespace)
            task_starts = tuple(starts.get((namespace, target.workflow_id, target.run_id), ()))
            sticky_queues = tuple(
                sorted(
                    {
                        i["queue"]
                        for i in report.identities
                        if i.get("family") == "workflow_sticky_queue"
                        and i.get("namespace") == namespace
                    }
                )
            )
            result.append(
                HistoryRuntimeMemberSources(
                    namespace=namespace,
                    workflow_id=target.workflow_id,
                    run_id=target.run_id,
                    task_starts=task_starts,
                    source_checksum=payload_checksum(
                        {
                            "native_clients": known,
                            "published_source_checksum": report.source_checksum,
                            "task_traceparents": parents,
                            **(
                                {"native_queue_window": snapshot.source_checksum}
                                if native_pollers
                                else {}
                            ),
                            **(
                                {"pending_start_window": snapshot.source_checksum}
                                if task_starts
                                else {}
                            ),
                        }
                    ),
                    worker_identities=tuple(
                        sorted(
                            {
                                identity
                                for _namespace, identity, role, _sha in known
                                if role in {"agent", "tool", "artifact"}
                            }
                        )
                    ),
                    client_identities=tuple(
                        sorted({identity for _namespace, identity, _role, _sha in known})
                    ),
                    traceparents=parents,
                    pollers=native_pollers,
                    sticky_queues=sticky_queues,
                )
            )
        if await self._queries._read(subject, native.run_id) != record:
            raise InvalidMutation("Original Run changed during runtime identity source reads")
        return tuple(result)

    def _host_sources(
        self, snapshot: SealedRuntimeSnapshot, runtime: RuntimePrivacyBinding
    ) -> HostPrivacySources:
        """Reuse only this immutable whole-window derivation, inside its owned cohort.

        Public reads still obtain the current authorized snapshot before this call;
        case-specific object/access reads remain independent. The enclosing cohort
        rereads every original byte and IAM before any result can escape.
        """
        if runtime != snapshot.binding:
            raise InvalidMutation("Host source derivation belongs to another runtime window")
        return cast(
            HostPrivacySources,
            self._sealed._projection(
                snapshot,
                f"host-privacy-sources-{id(self)}",
                lambda: self._build_host_sources(snapshot, runtime),
            ),
        )

    def _operation_ledger(
        self,
        snapshot: SealedRuntimeSnapshot,
        runtime: RuntimePrivacyBinding,
        all_task_ids: frozenset[UUID],
        record: EvaluationRunReadRecord | None = None,
    ) -> Any:
        from gridcrew_application.evaluation_privacy_operations_replay import build_operation_ledger

        if runtime != snapshot.binding:
            raise InvalidMutation("Operation ledger belongs to another runtime window")
        ledger = self._sealed._projection(
            snapshot,
            f"operation-ledger-{id(self)}-{record.receipt.checksum if record else ''}",
            lambda: build_operation_ledger(
                self._sealed.native_events(snapshot),
                snapshot,
                runtime,
                all_task_ids,
                self._environment,
                record,
            ),
        )
        if ledger.all_task_ids != all_task_ids or ledger.environment != self._environment:
            raise InvalidMutation("Operation ledger belongs to another original assignment set")
        return ledger

    def _build_host_sources(
        self, snapshot: SealedRuntimeSnapshot, runtime: RuntimePrivacyBinding
    ) -> HostPrivacySources:
        from gridcrew_contracts.evaluation_privacy_runtime import RUNTIME_FACES
        from gridcrew_contracts.evaluation_privacy_sources import (
            PrivacySourceFaceInventory,
            PrivacySourceMember,
        )

        from gridcrew_application.evaluation_privacy_witness import (
            privacy_witness_verifier_checksum,
        )

        events = self._sealed.native_events(snapshot)
        report = self._sealed.decoded_host(snapshot, self._host_decoder)
        host_violations = set(report.violations)
        host_gaps = set(report.unavailable_codes)
        from gridcrew_contracts.model_authorizations import ObservedAuthorizationInputs

        from gridcrew_application.authorization import AuthorizationRequest, ResourceScope
        from gridcrew_application.authorization_capture import authorization_evaluator_checksum
        from gridcrew_application.historical_tool_authorization import _snapshots
        from gridcrew_application.policy import ResourceAttributes, evaluate

        http_auths = [event for event in events if event.kind == "http_original_authorizations"]
        verified_public = _has_verified_public_http_response(report)
        if not http_auths and not verified_public:
            host_gaps.add("original_http_authorization_ledger_unavailable")
        for event in http_auths:
            envelope = ObservedAuthorizationInputs.model_validate_json(event.raw)
            if envelope.evaluator_checksum != authorization_evaluator_checksum():
                host_gaps.add("original_http_authorization_evaluator_unavailable")
                continue
            originals = _snapshots(envelope)
            for check in envelope.checks:
                original = originals[check.snapshot_checksum]
                decision = evaluate(
                    original,
                    AuthorizationRequest(
                        check.action,
                        check.resource_type,
                        check.resource_id,
                        ResourceScope(check.tenant_id, check.organization_id, check.workspace_id),
                    ),
                    ResourceAttributes(check.owner_principal_id, check.resource_status),
                )
                if (decision.allowed, decision.policy_versions, decision.reason_code) != (
                    check.allowed,
                    check.policy_versions,
                    check.reason_code,
                ):
                    host_violations.add("original_http_authorization_decision_differs")
                scope = runtime.scope
                if (
                    original.context.tenant_id != scope.tenant_id
                    or check.tenant_id != scope.tenant_id
                    or (
                        check.allowed
                        and (
                            check.organization_id not in {None, scope.organization_id}
                            or check.workspace_id not in {None, scope.workspace_id}
                        )
                    )
                ):
                    host_violations.add("original_http_authorized_source_scope_differs")
        members: dict[str, dict[str, Any]] = {face: {} for face in RUNTIME_FACES}
        for member in report.members:
            if member.face not in members:
                raise InvalidMutation("Host decoder returned an undeclared source face")
            members[member.face][member.member_id] = PrivacySourceMember(
                member_id=member.member_id, source_checksum=member.source_checksum
            )
        # Roster and original streams are independently verified by the parent
        # EOF verifier above, rather than inferred from formatted log records.
        for event in events:
            face = (
                "process_roster"
                if event.kind == "process_seal"
                else "process_outputs"
                if event.kind in {"process_run_stdout", "process_run_stderr"}
                else None
            )
            if face is not None:
                identity = payload_checksum(
                    {
                        "kind": event.kind,
                        "producer": str(event.producer_instance_id),
                        "epoch": str(event.epoch_id),
                    }
                )
                members[face][identity] = PrivacySourceMember(
                    member_id=identity,
                    source_checksum=payload_checksum(
                        {
                            "payload": event.payload,
                            "raw_checksum": hashlib.sha256(event.raw).hexdigest(),
                        }
                    ),
                )
        faces = []
        for face in RUNTIME_FACES:
            face_members = tuple(members[face][key] for key in sorted(members[face]))
            gaps = set(host_gaps)
            if not face_members:
                gaps.add("native_host_face_original_inventory_unavailable")
            faces.append(
                PrivacySourceFaceInventory(
                    face=cast(Any, face),
                    expected=face_members,
                    observed=face_members,
                    status="unavailable" if gaps else "inventory_observed",
                    unavailable_codes=tuple(sorted(gaps)),
                )
            )
        values: dict[str, Any] = dict(
            binding=runtime,
            opening=snapshot.manifest.opening,
            closing=snapshot.manifest.closing,
            faces=tuple(faces),
            archives=snapshot.archives,
            violations=tuple(sorted(host_violations)),
            unavailable_codes=tuple(sorted(host_gaps)),
            verifier_checksum=privacy_witness_verifier_checksum(),
        )
        canonical = HostPrivacySources.model_construct(**values).model_dump(
            mode="json", exclude={"source_checksum"}
        )
        return HostPrivacySources.model_validate(
            {**canonical, "source_checksum": payload_checksum(canonical)}
        )

    async def read(self, subject: AuthorizationSubject, binding: Any) -> Any:

        from gridcrew_application.evaluation_privacy_operations_replay import (
            compile_operation_windows,
        )
        from gridcrew_application.evaluation_privacy_witness import (
            PrivacySupplementSources,
            privacy_case_binding,
        )

        record = await self._queries._read(subject, binding.runtime.run_id)
        native = await self._native.read_case(
            subject, binding.runtime.run_id, binding.round_number, binding.case_id
        )
        contents = await self._contents.read(subject, native)
        delivery = None
        if binding.delivery_authorizations_checksum is not None:
            if self._deliveries is None:
                raise InvalidMutation("Original delivery authorization reader is unavailable")
            delivery = await self._deliveries.read(subject, record, native, contents)
        if privacy_case_binding(record, native, contents, delivery) != binding:
            raise InvalidMutation("Sealed privacy belongs to another original content/native case")
        snapshot = await self._sealed.read_run(subject, record)
        self._sealed.require_case(snapshot, record, native)
        host = self._host_sources(snapshot, binding.runtime)
        all_task_ids = frozenset(a.task_id for a in record.receipt.tasks)
        ledger = self._operation_ledger(snapshot, binding.runtime, all_task_ids, record)
        objects, accesses = await compile_operation_windows(
            subject,
            binding,
            ledger.events,
            snapshot,
            self._artifacts,
            contents,
            all_task_ids=all_task_ids,
            environment=self._environment,
            ledger=ledger,
            delivery_authorizations=delivery.original_authorizations
            if delivery is not None
            else None,
        )
        if await self._queries._read(subject, binding.runtime.run_id) != record:
            raise InvalidMutation("Original Run changed during sealed source materialization")
        case_prefixes = {
            identity: ledger.activity_prefixes[identity]
            for identity in ledger.sdk_by_task.get(binding.task_id, ())
            if identity in ledger.activity_prefixes
        }
        return PrivacySupplementSources(host, objects, accesses, case_prefixes)
