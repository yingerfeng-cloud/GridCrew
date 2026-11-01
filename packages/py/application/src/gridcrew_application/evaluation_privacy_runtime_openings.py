"""Current-authorized pre-dispatch sources from the private owned-parent producer.

New Runs select a reserved server index. Historical verification always reopens
its original M1 references; an evaluation does not require old processes alive.
"""

from __future__ import annotations

from typing import Any, Literal, Never, Protocol, cast

from gridcrew_contracts.assembly import FrozenContract
from gridcrew_contracts.evaluation_privacy_runtime import RuntimeArchiveReference
from gridcrew_contracts.evaluation_privacy_sources import (
    EvaluationPrivacyPlan,
    PrivacySourceReference,
)
from gridcrew_contracts.json_values import decode_json
from gridcrew_domain.assembly import payload_checksum
from pydantic import Field

from gridcrew_application import ArtifactService, AuthorizationSubject, InvalidMutation
from gridcrew_application.evaluation_privacy_witness import ProtectedPrivacyArchiveReader

OPENING_KIND = "evaluation_privacy_runtime_opening_v1"
OPENING_SOURCE = "gridcrew.m3.owned-privacy-opening.v1"


class NativeOpeningDocument(FrozenContract):
    profile: Literal["gridcrew.evaluation.native-opening.v1"] = (
        "gridcrew.evaluation.native-opening.v1"
    )
    plan: EvaluationPrivacyPlan
    kind: Literal["process_roster", "route_inventory"]
    originals: tuple[dict[str, Any], ...] = Field(min_length=1, max_length=256)
    producer_checksum: str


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
            doc = NativeOpeningDocument.model_validate(
                decode_json(first.content, max_bytes=262144, max_depth=48, max_nodes=65536)
            )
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
    from uuid import uuid5

    from gridcrew_application.authorization_capture import observe_authorizations

    if plan.window_id is None or plan.witness_verifier_checksum is None:
        raise InvalidMutation("Native opening requires its exact v2 window and frozen producer")
    originals = verify_owned_opening(owned_opening, plan)
    if not isinstance(originals, tuple) or len(originals) != 2:
        raise InvalidMutation("Owned parent must return actual roster and route originals")
    refs = []
    with observe_authorizations(max_checks=8192) as actual:
        for kind, rows in zip(("process_roster", "route_inventory"), originals, strict=True):
            doc = NativeOpeningDocument(
                plan=plan,
                kind=cast(Any, kind),
                originals=tuple(rows),
                producer_checksum=plan.witness_verifier_checksum,
            )
            reference = await archives.upload(
                subject, plan.scope, uuid5(plan.window_id, kind), kind.replace("_", "-"), doc
            )
            if await archives.read(subject, plan.scope, reference, NativeOpeningDocument) != doc:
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
