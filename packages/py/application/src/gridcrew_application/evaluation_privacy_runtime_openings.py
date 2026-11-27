"""Current-authorized pre-dispatch sources from the private owned-parent producer.

New Runs select a reserved server index. Historical verification always reopens
its original M1 references; an evaluation does not require old processes alive.
"""

from __future__ import annotations

import base64
import hashlib
import json
from typing import Annotated, Any, Literal, Never, Protocol, Self, cast
from uuid import UUID, uuid5

from gridcrew_contracts.assembly import Checksum, FrozenContract
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.evaluation_journal_closings import JournalArchiveReference
from gridcrew_contracts.evaluation_privacy_runtime import (
    RuntimeArchiveReference,
    RuntimePrivacyBinding,
)
from gridcrew_contracts.evaluation_privacy_sources import (
    EvaluationPrivacyPlan,
    PrivacySourceReference,
)
from gridcrew_contracts.json_values import decode_json
from gridcrew_domain.assembly import payload_checksum
from pydantic import Field, model_validator

from gridcrew_application import ArtifactService, AuthorizationSubject, InvalidMutation
from gridcrew_application.evaluation_privacy_witness import ProtectedPrivacyArchiveReader

OPENING_KIND = "evaluation_privacy_runtime_opening_v1"
OPENING_SOURCE = "gridcrew.m3.owned-privacy-opening.v1"


def runtime_opening_evidence_id(tenant: UUID, window: UUID) -> UUID:
    return uuid5(UUID("1fd5b086-eb1e-5ecf-8508-9469472a030a"), f"{tenant}:{window}")


class NativeOpeningDocument(FrozenContract):
    profile: Literal["gridcrew.evaluation.native-opening.v1"] = (
        "gridcrew.evaluation.native-opening.v1"
    )
    plan: EvaluationPrivacyPlan
    kind: Literal["process_roster", "route_inventory"]
    originals: tuple[dict[str, Any], ...] = Field(min_length=1, max_length=256)
    producer_checksum: str


_OPENING_CHUNK_BYTES = 49152
_OPENING_MAX_BYTES = 128 * _OPENING_CHUNK_BYTES


def _opening_bytes(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _opening_binding(plan: EvaluationPrivacyPlan) -> RuntimePrivacyBinding:
    if plan.window_id is None:
        raise InvalidMutation("Original v2 opening window required")
    return RuntimePrivacyBinding(
        scope=plan.scope,
        run_id=plan.run_id,
        snapshot_checksum=plan.snapshot_checksum,
        source_plan_checksum=plan.checksum,
        window_id=plan.window_id,
    )


class NativeOpeningPage(FrozenContract):
    """A bounded byte fragment, never a replacement expected-member assertion."""

    profile: Literal["gridcrew.evaluation.native-opening-page.v1"] = (
        "gridcrew.evaluation.native-opening-page.v1"
    )
    binding: RuntimePrivacyBinding
    kind: Literal["process_roster", "route_inventory"]
    producer_checksum: Checksum
    full_checksum: Checksum
    full_size_bytes: Annotated[int, Field(strict=True, ge=1, le=_OPENING_MAX_BYTES)]
    part: Annotated[int, Field(strict=True, ge=0, le=127)]
    parts: Annotated[int, Field(strict=True, ge=1, le=128)]
    raw_base64: Annotated[str, Field(max_length=65536)]
    raw_checksum: Checksum

    @model_validator(mode="after")
    def original_fragment(self) -> Self:
        raw = base64.b64decode(self.raw_base64, validate=True)
        expected_parts = (self.full_size_bytes + _OPENING_CHUNK_BYTES - 1) // _OPENING_CHUNK_BYTES
        expected_bytes = min(
            _OPENING_CHUNK_BYTES, self.full_size_bytes - self.part * _OPENING_CHUNK_BYTES
        )
        if (
            self.parts != expected_parts
            or self.part >= self.parts
            or len(raw) != expected_bytes
            or hashlib.sha256(raw).hexdigest() != self.raw_checksum
        ):
            raise ValueError("Opening page differs from its original bounded fragment")
        return self


class NativeOpeningPages(FrozenContract):
    profile: Literal["gridcrew.evaluation.native-opening-pages.v1"] = (
        "gridcrew.evaluation.native-opening-pages.v1"
    )
    binding: RuntimePrivacyBinding
    kind: Literal["process_roster", "route_inventory"]
    producer_checksum: Checksum
    full_checksum: Checksum
    full_size_bytes: Annotated[int, Field(strict=True, ge=1, le=_OPENING_MAX_BYTES)]
    pages: tuple[JournalArchiveReference, ...] = Field(min_length=1, max_length=128)

    @model_validator(mode="after")
    def complete_parts(self) -> Self:
        expected = (self.full_size_bytes + _OPENING_CHUNK_BYTES - 1) // _OPENING_CHUNK_BYTES
        if len(self.pages) != expected or len(set(self.pages)) != len(self.pages):
            raise ValueError("Opening manifest omits or duplicates a bounded page")
        return self


def _prepare_opening_document(
    doc: NativeOpeningDocument,
) -> tuple[NativeOpeningDocument, tuple[NativeOpeningPage, ...]]:
    """Validate the full logical graph before any M1 write, then frame if needed."""
    full = _opening_bytes(doc.model_dump(mode="json"))
    decoded = decode_json(full, max_bytes=_OPENING_MAX_BYTES, max_depth=24, max_nodes=262144)
    # Framing cannot silently bypass the original assembly integer-only policy.
    stack = [decoded]
    while stack:
        item = stack.pop()
        if isinstance(item, float):
            raise ValueError("opening JSON requires integer numbers")
        if isinstance(item, dict):
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    original = NativeOpeningDocument.model_validate(decoded)
    try:
        assembly_bytes(original.model_dump(mode="json"))
    except ValueError:
        parts = (len(full) + _OPENING_CHUNK_BYTES - 1) // _OPENING_CHUNK_BYTES
        pages = []
        for part in range(parts):
            chunk = full[part * _OPENING_CHUNK_BYTES : (part + 1) * _OPENING_CHUNK_BYTES]
            pages.append(
                NativeOpeningPage(
                    binding=_opening_binding(original.plan),
                    kind=original.kind,
                    producer_checksum=original.producer_checksum,
                    full_checksum=hashlib.sha256(full).hexdigest(),
                    full_size_bytes=len(full),
                    part=part,
                    parts=parts,
                    raw_base64=base64.b64encode(chunk).decode("ascii"),
                    raw_checksum=hashlib.sha256(chunk).hexdigest(),
                )
            )
        return original, tuple(pages)
    return original, ()


async def _read_opening_document(
    subject: AuthorizationSubject,
    plan: EvaluationPrivacyPlan,
    kind: str,
    ref: RuntimeArchiveReference,
    first: Any,
    archives: Any,
) -> NativeOpeningDocument:
    value = decode_json(first.content, max_bytes=262144, max_depth=24, max_nodes=65536)
    if not isinstance(value, dict) or value.get("profile") != (
        "gridcrew.evaluation.native-opening-pages.v1"
    ):
        return NativeOpeningDocument.model_validate(value)
    root = NativeOpeningPages.model_validate(value)
    if (
        root.binding != _opening_binding(plan)
        or root.kind != kind
        or root.producer_checksum != plan.witness_verifier_checksum
    ):
        raise InvalidMutation("Opening manifest belongs to another original plan or producer")
    fragments, observed = [], []
    for number, page_ref in enumerate(root.pages):
        native_ref = ref.model_copy(update={"reference": page_ref})
        downloaded = await archives.read(subject, native_ref)
        page = NativeOpeningPage.model_validate(
            decode_json(downloaded.content, max_bytes=262144, max_depth=24, max_nodes=65536)
        )
        if (
            page.binding != root.binding
            or page.kind != root.kind
            or page.producer_checksum != root.producer_checksum
            or page.full_checksum != root.full_checksum
            or page.full_size_bytes != root.full_size_bytes
            or page.part != number
            or page.parts != len(root.pages)
        ):
            raise InvalidMutation("Opening pages reorder, omit or substitute original source")
        fragments.append(base64.b64decode(page.raw_base64, validate=True))
        observed.append((native_ref, downloaded))
    full = b"".join(fragments)
    if len(full) != root.full_size_bytes or hashlib.sha256(full).hexdigest() != root.full_checksum:
        raise InvalidMutation("Opening complete original graph bytes differ")
    doc = NativeOpeningDocument.model_validate(
        decode_json(full, max_bytes=_OPENING_MAX_BYTES, max_depth=24, max_nodes=262144)
    )
    # Reapply the full logical graph policy used by the original writer.
    _prepare_opening_document(doc)
    if _opening_bytes(doc.model_dump(mode="json")) != full:
        raise InvalidMutation("Opening graph is not its canonical original source")
    # Keep every source page under today's authority through the full graph read.
    for native_ref, downloaded in observed:
        if await archives.read(subject, native_ref) != downloaded:
            raise InvalidMutation("Opening page M1/current IAM changed")
    return doc


class RuntimeOpeningIndex(Protocol):
    async def select(self, plan: EvaluationPrivacyPlan) -> Any: ...


class ProtectedRuntimeOpenings:
    def __init__(self, index: RuntimeOpeningIndex, artifacts: ArtifactService) -> None:
        self._index, self._artifacts = index, artifacts
        self._archives = ProtectedPrivacyArchiveReader(artifacts)

    async def capture(
        self, subject: AuthorizationSubject, snapshot: Any, plan: EvaluationPrivacyPlan
    ) -> tuple[PrivacySourceReference, PrivacySourceReference]:
        selected = await self._index.select(plan)
        if selected is None:
            raise InvalidMutation("Actual owned parent pre-dispatch source is unavailable")
        before = await self._artifacts.get_evidence(subject, selected.id)
        s = plan.scope
        details = before.verification_details
        if (
            before != selected
            or (before.tenant_id, before.organization_id, before.workspace_id)
            != (s.tenant_id, s.organization_id, s.workspace_id)
            or (before.source_kind, before.source, before.verification_status)
            != (OPENING_KIND, OPENING_SOURCE, "verified")
            or details.get("plan_checksum") != plan.checksum
            or before.checksum != payload_checksum(details)
        ):
            raise InvalidMutation("Opening index is not its original server-owned exact plan")
        roster = PrivacySourceReference.model_validate(details.get("process_roster"))
        routes = PrivacySourceReference.model_validate(details.get("route_inventory"))
        await self.verify(subject, plan, roster, routes)
        if (
            await self._artifacts.get_evidence(subject, before.id) != before
            or await self._index.select(plan) != selected
        ):
            raise InvalidMutation("Opening index/current read authority changed before dispatch")
        return roster, routes

    async def verify(
        self,
        subject: AuthorizationSubject,
        plan: EvaluationPrivacyPlan,
        roster: PrivacySourceReference,
        routes: PrivacySourceReference,
    ) -> None:
        from gridcrew_contracts.evaluation_journal_closings import JournalArchiveReference

        if plan.window_id is None:
            raise InvalidMutation("Native opening requires its exact v2 window")

        for source, kind in ((roster, "process_roster"), (routes, "route_inventory")):
            if (
                source.kind != kind
                or source.scope != plan.scope
                or source.source_checksum != source.artifact.checksum
            ):
                raise InvalidMutation("Native opening substitutes an original scope or byte source")
            # The reference itself does not grant permission. Re-read both M1
            # metadata and full original bytes under today's independent reader.
            ref = RuntimeArchiveReference(
                reference=JournalArchiveReference(
                    artifact=source.artifact,
                    upload_evidence_id=source.evidence_id,
                    uploaded_by=source.captured_by,
                    size_bytes=source.size_bytes,
                ),
                scope=source.scope,
                captured_at=source.captured_at,
                producer_instance_id=plan.window_id,
            )
            first = await self._archives.read(subject, ref)
            doc = await _read_opening_document(subject, plan, kind, ref, first, self._archives)
            if (
                doc.plan != plan
                or doc.kind != kind
                or doc.producer_checksum != plan.witness_verifier_checksum
            ):
                raise InvalidMutation(
                    "Original native opening belongs to another plan or producer implementation"
                )
            if kind == "process_roster":
                roles = [row.get("role") for row in doc.originals]
                if not {"api", "agent", "tool", "artifact"} <= set(roles):
                    raise InvalidMutation("Native opening omits an application role")
                identities = set()
                for row in doc.originals:
                    identity = row.get("identity")
                    if (
                        not isinstance(identity, dict)
                        or not identity.get("native_started")
                        or not identity.get("ps_sha256")
                        or not identity.get("orig_argv")
                    ):
                        raise InvalidMutation("Native opening lacks original PID/start/argv")
                    key = (row.get("producer_instance_id"), row.get("epoch_id"))
                    if key in identities:
                        raise InvalidMutation("Native opening process epoch is duplicated")
                    identities.add(key)
            if await self._archives.read(subject, ref) != first:
                raise InvalidMutation("Native opening M1/current IAM changed")


_OPENING_ISSUER = object()


class OwnedOpeningRegistration:
    __slots__ = ("_issuer", "details", "plan")

    def __init__(
        self, issuer: object, plan: EvaluationPrivacyPlan, details: dict[str, Any]
    ) -> None:
        if issuer is not _OPENING_ISSUER:
            raise TypeError("Actual owned parent opening required")
        self._issuer, self.plan, self.details = issuer, plan, details

    def __reduce__(self) -> Never:
        raise TypeError("Native opening is not a caller DTO")


def validate_opening_registration(value: object) -> tuple[EvaluationPrivacyPlan, dict[str, Any]]:
    if type(value) is not OwnedOpeningRegistration or value._issuer is not _OPENING_ISSUER:
        raise InvalidMutation("An uploaded assertion cannot register native opening provenance")
    return EvaluationPrivacyPlan.model_validate(value.plan.model_dump()), dict(value.details)


async def archive_native_opening(
    subject: AuthorizationSubject,
    plan: EvaluationPrivacyPlan,
    owned_opening: object,
    archives: Any,
    *,
    verify_owned_opening: Any,
) -> OwnedOpeningRegistration:
    """Use the finite code-pinned parent verifier, then ordinary M1 upload/readback.

    The Worker-layer concrete verifier accepts only its own actual Popen/pipe
    opening capability and checks native parent/PID/start/argv and source pins.
    No public route exposes this function or the verifier argument.
    """
    from datetime import UTC, datetime

    from gridcrew_application.authorization_capture import observe_authorizations

    if plan.window_id is None or plan.witness_verifier_checksum is None:
        raise InvalidMutation("Native opening requires its exact v2 window and frozen producer")
    originals = verify_owned_opening(owned_opening, plan)
    if not isinstance(originals, tuple) or len(originals) != 2:
        raise InvalidMutation("Owned parent must return actual roster and route originals")
    documents = [
        _prepare_opening_document(
            NativeOpeningDocument(
                plan=plan,
                kind=cast(Any, kind),
                originals=tuple(rows),
                producer_checksum=plan.witness_verifier_checksum,
            )
        )
        for kind, rows in zip(("process_roster", "route_inventory"), originals, strict=True)
    ]
    refs = []
    with observe_authorizations(max_checks=8192) as actual:
        for doc, pages in documents:
            kind = doc.kind
            archived: NativeOpeningDocument | NativeOpeningPages = doc
            if pages:
                page_refs = []
                for page in pages:
                    page_ref = await archives.upload(
                        subject,
                        plan.scope,
                        uuid5(plan.window_id, f"{kind}:page:{page.full_checksum}:{page.part}"),
                        "opening-page",
                        page,
                    )
                    if (
                        await archives.read(subject, plan.scope, page_ref, NativeOpeningPage)
                        != page
                    ):
                        raise InvalidMutation("Actual pre-dispatch M1 page readback differs")
                    page_refs.append(page_ref)
                first_page = pages[0]
                archived = NativeOpeningPages(
                    binding=first_page.binding,
                    kind=kind,
                    producer_checksum=doc.producer_checksum,
                    full_checksum=first_page.full_checksum,
                    full_size_bytes=first_page.full_size_bytes,
                    pages=tuple(page_refs),
                )
            reference = await archives.upload(
                subject, plan.scope, uuid5(plan.window_id, kind), kind.replace("_", "-"), archived
            )
            if await archives.read(subject, plan.scope, reference, type(archived)) != archived:
                raise InvalidMutation("Actual pre-dispatch M1 readback differs")
            refs.append(
                PrivacySourceReference(
                    kind=cast(Any, kind),
                    scope=plan.scope,
                    artifact=reference.artifact,
                    evidence_id=reference.upload_evidence_id,
                    source_checksum=reference.artifact.checksum,
                    captured_by=subject.principal_id,
                    captured_at=datetime.now(UTC),
                    size_bytes=reference.size_bytes,
                )
            )
    envelope = actual.envelope()
    if envelope is None or actual.unavailable_codes:
        raise InvalidMutation("Original opening archive authority is unavailable")
    details = dict(
        plan_checksum=plan.checksum,
        window_id=str(plan.window_id),
        run_id=str(plan.run_id),
        snapshot_checksum=plan.snapshot_checksum,
        process_roster=refs[0].model_dump(mode="json"),
        route_inventory=refs[1].model_dump(mode="json"),
        original_archive_authorizations=envelope.model_dump(mode="json"),
    )
    return OwnedOpeningRegistration(_OPENING_ISSUER, plan, details)
