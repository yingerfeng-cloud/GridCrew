"""Capture pre-dispatch journal boundaries through Gateway and ordinary M1 uploads.

An upload Evidence verifies stored bytes only. The opening is never a complete case
window, a proof of zero operations or a score. Run creation owns its atomic binding.
"""

import hashlib
from collections.abc import AsyncIterator
from typing import Protocol

from gridcrew_contracts.assembly import AssetVersionContract, PayloadReference
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.evaluation_journals import (
    OPENING_MAX_BYTES,
    EvaluationJournalAnchor,
    EvaluationJournalOpening,
    EvaluationJournalOpeningDocument,
)
from gridcrew_contracts.evaluation_runs import EvaluationRunSnapshot
from gridcrew_contracts.json_values import decode_json
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application import ArtifactService, AuthorizationSubject, InvalidMutation


def opening_snapshot_checksum(snapshot: EvaluationRunSnapshot) -> str:
    return payload_checksum(
        snapshot.model_dump(mode="json", exclude={"journal_opening", "privacy_opening"})
    )


class EvaluationJournalReader(Protocol):
    async def read_opening(
        self,
        subject: AuthorizationSubject,
        snapshot: EvaluationRunSnapshot,
        environments: tuple[AssetVersionContract, ...],
    ) -> EvaluationJournalOpeningDocument: ...

    async def require_current(
        self, subject: AuthorizationSubject, document: EvaluationJournalOpeningDocument
    ) -> None: ...


class EvaluationRunJournalOpenings(Protocol):
    async def capture(
        self,
        subject: AuthorizationSubject,
        snapshot: EvaluationRunSnapshot,
        environments: tuple[AssetVersionContract, ...],
    ) -> EvaluationJournalOpening: ...

    async def verify(
        self,
        subject: AuthorizationSubject,
        snapshot: EvaluationRunSnapshot,
        environments: tuple[AssetVersionContract, ...],
    ) -> None: ...


class EvaluationJournalStartAdmission(Protocol):
    async def require_start(
        self,
        subject: AuthorizationSubject,
        snapshot: EvaluationRunSnapshot,
        environments: tuple[AssetVersionContract, ...],
    ) -> None: ...


def opening_anchors(
    document: EvaluationJournalOpeningDocument,
) -> tuple[EvaluationJournalAnchor, ...]:
    return tuple(
        EvaluationJournalAnchor(
            environment=o.request.environment,
            source_scope=o.page().scope,
            covered_environments=o.covered_environments,
            instance_id=o.page().instance_id,
            document_sequence=o.page().document_end_sequence,
            publication_sequence=o.page().publication_end_sequence,
            response_checksum=hashlib.sha256(o.raw_response.encode("utf-8")).hexdigest(),
            gateway_checksum=o.gateway_checksum,
            observed_at=o.observed_at,
        )
        for o in document.observations
    )


class EvaluationJournalOpeningService:
    def __init__(self, reader: EvaluationJournalReader, artifacts: ArtifactService) -> None:
        self._reader, self._artifacts = reader, artifacts

    @staticmethod
    def _bound(
        subject: AuthorizationSubject,
        snapshot: EvaluationRunSnapshot,
        environments: tuple[AssetVersionContract, ...],
        document: EvaluationJournalOpeningDocument,
    ) -> None:
        if (
            (document.run_id, document.scope, document.snapshot_checksum, document.captured_by)
            != (
                snapshot.run_id,
                snapshot.scope,
                opening_snapshot_checksum(snapshot),
                subject.principal_id,
            )
            or subject.tenant_id != snapshot.scope.tenant_id
            or {r for o in document.observations for r in o.covered_environments}
            != set(environments)
            or any(
                o.page().exclusive_owner not in (None, snapshot.run_id)
                for o in document.observations
            )
        ):
            raise InvalidMutation("Journal opening differs from its exact original run sources")

    async def capture(
        self,
        subject: AuthorizationSubject,
        snapshot: EvaluationRunSnapshot,
        environments: tuple[AssetVersionContract, ...],
    ) -> EvaluationJournalOpening:
        document = await self._reader.read_opening(subject, snapshot, environments)
        document = EvaluationJournalOpeningDocument.model_validate(document.model_dump())
        self._bound(subject, snapshot, environments, document)
        content = assembly_bytes(document.model_dump(mode="json"))
        if len(content) > OPENING_MAX_BYTES:
            raise InvalidMutation("Journal opening archive exceeds its fixed byte bound")
        checksum = hashlib.sha256(content).hexdigest()
        await self._reader.require_current(subject, document)
        assert snapshot.scope.workspace_id is not None
        artifact = await self._artifacts.create_artifact(
            subject,
            workspace_id=snapshot.scope.workspace_id,
            business_key="eval-journal-opening-" + snapshot.run_id.hex,
            title="M3 evaluation journal opening",
            idempotency_key=f"eval-journal-opening:{snapshot.run_id}:artifact",
        )

        async def chunks() -> AsyncIterator[bytes]:
            yield content

        upload = await self._artifacts.upload_version(
            subject,
            artifact.id,
            filename="evaluation-journal-opening.json",
            media_type="application/json",
            chunks=chunks(),
            expected_checksum=checksum,
            idempotency_key=f"eval-journal-opening:{snapshot.run_id}:{checksum}",
        )
        if (
            upload.state != "committed"
            or upload.actor_id != subject.principal_id
            or upload.artifact_version.artifact_id != artifact.id
            or upload.artifact_version.checksum != checksum
            or upload.artifact_version.size_bytes != len(content)
            or upload.evidence.actor_id != subject.principal_id
            or upload.evidence.checksum != checksum
            or upload.evidence.verification_status != "verified"
        ):
            raise InvalidMutation("Journal opening requires its real committed M1 upload")
        opening = EvaluationJournalOpening(
            run_id=snapshot.run_id,
            snapshot_checksum=document.snapshot_checksum,
            captured_by=subject.principal_id,
            artifact=PayloadReference(
                artifact_id=artifact.id,
                artifact_version=upload.artifact_version.version,
                checksum=checksum,
            ),
            upload_evidence_id=upload.evidence.id,
            size_bytes=len(content),
            collector_checksum=document.collector_checksum,
            anchors=opening_anchors(document),
        )
        bound = snapshot.model_copy(update={"journal_opening": opening})
        await self.verify(subject, bound, environments)
        return opening

    async def verify(
        self,
        subject: AuthorizationSubject,
        snapshot: EvaluationRunSnapshot,
        environments: tuple[AssetVersionContract, ...],
    ) -> None:
        opening = snapshot.journal_opening
        if opening is None:
            raise InvalidMutation("Evaluation run has no original pre-dispatch journal opening")
        artifact = await self._artifacts.get_artifact(subject, opening.artifact.artifact_id)
        evidence = await self._artifacts.get_evidence(subject, opening.upload_evidence_id)
        if (
            (artifact.tenant_id, artifact.organization_id, artifact.workspace_id, artifact.status)
            != (
                snapshot.scope.tenant_id,
                snapshot.scope.organization_id,
                snapshot.scope.workspace_id,
                "active",
            )
            or (evidence.tenant_id, evidence.organization_id, evidence.workspace_id)
            != (artifact.tenant_id, artifact.organization_id, artifact.workspace_id)
            or evidence.source_kind != "user_upload"
            or evidence.verification_status != "verified"
            or evidence.checksum != opening.artifact.checksum
            or evidence.actor_id != opening.captured_by
        ):
            raise InvalidMutation("Journal opening M1 scope or upload Evidence is unavailable")
        stored = await self._artifacts.download_bounded(
            subject,
            artifact.id,
            opening.artifact.artifact_version,
            max_bytes=OPENING_MAX_BYTES,
        )
        if (
            stored.media_type != "application/json"
            or stored.size_bytes != opening.size_bytes
            or stored.checksum != opening.artifact.checksum
            or hashlib.sha256(stored.content).hexdigest() != opening.artifact.checksum
        ):
            raise InvalidMutation("Journal opening archive bytes differ from their original pin")
        document = EvaluationJournalOpeningDocument.model_validate(
            decode_json(stored.content, max_bytes=OPENING_MAX_BYTES, max_depth=32)
        )
        self._bound(subject, snapshot, environments, document)
        if (
            opening.snapshot_checksum != document.snapshot_checksum
            or opening.collector_checksum != document.collector_checksum
            or opening.anchors != opening_anchors(document)
        ):
            raise InvalidMutation("Journal opening anchors differ from their archived observations")
        # Historical source heads are never re-captured on replay. Revalidate only
        # present permissions, exact environment versions and target admission.
        await self._reader.require_current(subject, document)
        current_artifact = await self._artifacts.get_artifact(subject, artifact.id)
        current_evidence = await self._artifacts.get_evidence(subject, evidence.id)
        if current_artifact != artifact or current_evidence != evidence:
            raise InvalidMutation("Journal archive or upload Evidence changed during readback")
