"""Immutable journal Evidence/link/Audit/Outbox; no evaluation lifecycle or scheduler."""

import hashlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from importlib.resources import files
from uuid import UUID, uuid5

from gridcrew_application import (
    ActorContext,
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSubject,
    IdempotencyConflict,
    InvalidMutation,
    MutationMetadata,
    ResourceAttributes,
    ResourceScope,
)
from gridcrew_application.evaluation_journal_closings import (
    JournalClosingReservation,
    journal_collection_id,
)
from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord
from gridcrew_application.policy import Action
from gridcrew_contracts.assembly import AssetVersionContract
from gridcrew_contracts.evaluation_journal_closings import (
    JOURNAL_CLOSING_KIND,
    EvaluationJournalClosingDocument,
    EvaluationJournalClosingReceipt,
    JournalArchiveReference,
)
from gridcrew_contracts.evaluation_suites import EvaluationSuiteSnapshot
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.artifacts import (
    _evidence_payload,
    _evidence_record,
    _link_payload,
    _link_record,
)
from gridcrew_persistence.change_log import append_change, lock_idempotency, replay_result
from gridcrew_persistence.evaluation_run_models import EvaluationRun
from gridcrew_persistence.evaluation_suite_models import SuiteVersion
from gridcrew_persistence.models import Artifact, ArtifactEvidenceLink, ArtifactVersion, Evidence
from gridcrew_persistence.selected_permissions import (
    require_current_action,
    require_current_actions,
)


class SqlEvaluationJournalClosings:
    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], authorization: AuthorizationService
    ) -> None:
        self._sessions, self._authorization = sessions, authorization

    def verifier_checksum(self) -> str:
        return payload_checksum(
            {
                name: hashlib.sha256(
                    files("gridcrew_persistence").joinpath(name).read_bytes()
                ).hexdigest()
                for name in (
                    "evaluation_journal_closings.py",
                    "selected_permissions.py",
                    "change_log.py",
                    "artifacts.py",
                )
            }
        )

    @asynccontextmanager
    async def reserve(
        self, subject: AuthorizationSubject, record: EvaluationRunReadRecord, key: str
    ) -> AsyncIterator[JournalClosingReservation]:
        identity = journal_collection_id(subject, record.snapshot.run_id, key)
        s = record.snapshot.scope
        context = await require_current_action(
            self._authorization,
            subject,
            AuthorizationRequest(
                Action.EVALUATION_READ.value,
                "evaluation_run",
                record.snapshot.run_id,
                ResourceScope(s.tenant_id, s.organization_id, s.workspace_id),
            ),
            ResourceAttributes(record.receipt.created_by, "active"),
        )
        metadata = MutationMetadata(
            "evaluation:journal_collect",
            f"evaluation-journal:{identity}",
            payload_checksum(
                {
                    "run_id": str(record.snapshot.run_id),
                    "run_checksum": record.receipt.checksum,
                    "actor": str(subject.principal_id),
                    "key": key,
                }
            ),
            context.policy_versions,
        )
        # This lock only serializes this immutable collection key. It does not lock
        # funding pools, poll Task state, execute business work or create an intent
        # scheduler. Native History remains the only lifecycle source.
        async with self._sessions() as session, session.begin():
            await lock_idempotency(session, context, metadata)
            reservation = _Reservation(
                session, self._authorization, subject, record, identity, metadata
            )
            await reservation._original()
            yield reservation


class _Reservation:
    def __init__(
        self,
        session: AsyncSession,
        authorization: AuthorizationService,
        subject: AuthorizationSubject,
        record: EvaluationRunReadRecord,
        identity: UUID,
        metadata: MutationMetadata,
    ) -> None:
        self._session, self._authorization, self._subject, self._record = (
            session,
            authorization,
            subject,
            record,
        )
        self._identity, self._metadata = identity, metadata

    async def _original(self) -> None:
        r = await self._session.get(EvaluationRun, self._record.snapshot.run_id)
        if (
            r is None
            or r.tenant_id != self._subject.tenant_id
            or r.snapshot != self._record.snapshot.model_dump(mode="json")
            or r.checksum != self._record.receipt.checksum
            or payload_checksum(r.snapshot) != r.checksum
            or r.requested_by != self._record.receipt.created_by
        ):
            raise InvalidMutation("Journal capture original Run configuration changed")

    async def environments(self) -> tuple[AssetVersionContract, ...]:
        s = self._record.snapshot
        row = await self._session.get(
            SuiteVersion, (s.scope.tenant_id, s.suite_id, s.suite_version)
        )
        if (
            row is None
            or row.checksum != s.suite_checksum
            or payload_checksum(row.snapshot) != s.suite_checksum
        ):
            raise InvalidMutation("Journal capture original Suite version differs")
        snapshot = EvaluationSuiteSnapshot.model_validate(row.snapshot)
        if (
            snapshot.suite_id,
            snapshot.version,
            snapshot.tenant_id,
            snapshot.organization_id,
            snapshot.workspace_id,
        ) != (
            s.suite_id,
            s.suite_version,
            s.scope.tenant_id,
            s.scope.organization_id,
            s.scope.workspace_id,
        ):
            raise InvalidMutation("Journal capture Suite scope differs from original Run")
        return snapshot.definition.environments

    async def _read_context(self, evidence_id: UUID) -> ActorContext:
        r = self._record
        s = r.snapshot.scope
        return await require_current_actions(
            self._authorization,
            self._subject,
            (
                (
                    AuthorizationRequest(
                        Action.EVALUATION_READ.value,
                        "evaluation_run",
                        r.snapshot.run_id,
                        ResourceScope(s.tenant_id, s.organization_id, s.workspace_id),
                    ),
                    ResourceAttributes(r.receipt.created_by, "active"),
                ),
                (
                    AuthorizationRequest(
                        Action.EVIDENCE_READ.value,
                        "evidence",
                        evidence_id,
                        ResourceScope(s.tenant_id, s.organization_id, s.workspace_id),
                    ),
                    ResourceAttributes(status="active"),
                ),
            ),
        )

    async def existing(self) -> EvaluationJournalClosingReceipt | None:
        identity = uuid5(self._identity, "evidence")
        context = await self._read_context(identity)
        replay = await replay_result(
            self._session, context, self._metadata, "evaluation_journal_closing"
        )
        row = await self._session.get(Evidence, identity)
        if replay is None and row is None:
            return None
        if replay is None or row is None:
            raise IdempotencyConflict("Journal closing original atomic receipt is incomplete")
        try:
            receipt = EvaluationJournalClosingReceipt.model_validate(replay)
        except ValueError:
            raise IdempotencyConflict("Journal closing original receipt is invalid") from None
        s = self._record.snapshot.scope
        link = await self._session.get(ArtifactEvidenceLink, receipt.link_id)
        if (
            (
                receipt.collection_id,
                receipt.run_id,
                receipt.run_checksum,
                receipt.created_by,
                receipt.evidence_id,
            )
            != (
                self._identity,
                self._record.snapshot.run_id,
                self._record.receipt.checksum,
                self._subject.principal_id,
                identity,
            )
            or (
                row.tenant_id,
                row.organization_id,
                row.workspace_id,
                row.source_kind,
                row.verification_status,
                row.actor_id,
            )
            != (
                s.tenant_id,
                s.organization_id,
                s.workspace_id,
                JOURNAL_CLOSING_KIND,
                "verified",
                self._subject.principal_id,
            )
            or row.checksum != receipt.manifest.artifact.checksum
            or row.verification_details.get("receipt") != receipt.model_dump(mode="json")
            or link is None
            or (
                link.tenant_id,
                link.artifact_id,
                link.artifact_version,
                link.evidence_id,
                link.status,
                link.relation_type,
            )
            != (
                s.tenant_id,
                receipt.manifest.artifact.artifact_id,
                receipt.manifest.artifact.artifact_version,
                identity,
                "active",
                "source",
            )
        ):
            raise InvalidMutation(
                "Journal closing Evidence/link differs from original complete observation"
            )
        return receipt

    async def _manifest(self, reference: JournalArchiveReference) -> None:
        s = self._record.snapshot.scope
        pin = reference.artifact
        parent = await self._session.get(Artifact, pin.artifact_id)
        version = await self._session.get(
            ArtifactVersion, (s.tenant_id, pin.artifact_id, pin.artifact_version)
        )
        upload = await self._session.get(Evidence, reference.upload_evidence_id)
        if (
            parent is None
            or parent.tenant_id != s.tenant_id
            or parent.workspace_id != s.workspace_id
            or parent.status != "active"
            or version is None
            or (version.checksum, version.size_bytes, version.media_type, version.created_by)
            != (pin.checksum, reference.size_bytes, "application/json", self._subject.principal_id)
            or version.storage_status != "available"
            or version.scan_status not in {"clean", "not_scanned"}
            or upload is None
            or (
                upload.tenant_id,
                upload.organization_id,
                upload.workspace_id,
                upload.actor_id,
                upload.source_kind,
                upload.verification_status,
                upload.checksum,
            )
            != (
                s.tenant_id,
                s.organization_id,
                s.workspace_id,
                self._subject.principal_id,
                "user_upload",
                "verified",
                pin.checksum,
            )
            or reference.uploaded_by != self._subject.principal_id
        ):
            raise InvalidMutation("Journal closing manifest has no matching committed M1 facts")

    async def save(
        self, document: EvaluationJournalClosingDocument, manifest: JournalArchiveReference
    ) -> EvaluationJournalClosingReceipt:
        s = self._record.snapshot.scope
        if (
            document.collection_id,
            document.run_id,
            document.run_checksum,
            document.scope,
            document.collector_id,
        ) != (
            self._identity,
            self._record.snapshot.run_id,
            self._record.receipt.checksum,
            s,
            self._subject.principal_id,
        ):
            raise InvalidMutation("Journal closing manifest belongs to another original collection")
        await self._original()
        if await self.existing() is not None:
            raise IdempotencyConflict("Journal closing already has an immutable original capture")
        await self._manifest(manifest)
        evidence_id, link_id = uuid5(self._identity, "evidence"), uuid5(self._identity, "link")
        targets = (
            (
                AuthorizationRequest(
                    Action.EVALUATION_READ.value,
                    "evaluation_run",
                    document.run_id,
                    ResourceScope(s.tenant_id, s.organization_id, s.workspace_id),
                ),
                ResourceAttributes(self._record.receipt.created_by, "active"),
            ),
            (
                AuthorizationRequest(
                    Action.EVIDENCE_CREATE.value,
                    "evidence",
                    None,
                    ResourceScope(s.tenant_id, s.organization_id, s.workspace_id),
                ),
                ResourceAttributes(status="active"),
            ),
            (
                AuthorizationRequest(
                    Action.EVIDENCE_READ.value,
                    "evidence",
                    evidence_id,
                    ResourceScope(s.tenant_id, s.organization_id, s.workspace_id),
                ),
                ResourceAttributes(status="active"),
            ),
            (
                AuthorizationRequest(
                    Action.ARTIFACT_EVIDENCE_LINK.value,
                    "artifact",
                    manifest.artifact.artifact_id,
                    ResourceScope(s.tenant_id, s.organization_id, s.workspace_id),
                ),
                ResourceAttributes(status="active"),
            ),
        )
        context = await require_current_actions(self._authorization, self._subject, targets)
        now = datetime.now(UTC)
        receipt = EvaluationJournalClosingReceipt(
            collection_id=self._identity,
            run_id=document.run_id,
            run_checksum=document.run_checksum,
            manifest=manifest,
            evidence_id=evidence_id,
            link_id=link_id,
            created_by=context.principal_id,
            created_at=now,
        )
        evidence = Evidence(
            id=evidence_id,
            tenant_id=s.tenant_id,
            organization_id=s.organization_id,
            workspace_id=s.workspace_id,
            source_kind=JOURNAL_CLOSING_KIND,
            source=f"evaluation-run:{document.run_id}",
            request_id=str(self._identity),
            service_or_model_version="gridcrew.evaluation.journal-closing.v1",
            data_time=now,
            checksum=manifest.artifact.checksum,
            verification_status="verified",
            verification_details={
                "verification": "complete_source_prefix_and_closed_native_parents_only",
                "service_journal_verification": "not_verified",
                "assessment": "not_scored",
                "attribution": "unreconciled_all_entries_retained",
                "native_boundary_checksum": document.native_boundary_checksum,
                "collector_checksum": document.collector_checksum,
                "receipt": receipt.model_dump(mode="json"),
            },
            schema_version=1,
            actor_id=context.principal_id,
            correlation_id=context.correlation_id,
            trace_id=context.trace_id,
            created_at=now,
        )
        link = ArtifactEvidenceLink(
            id=link_id,
            tenant_id=s.tenant_id,
            artifact_id=manifest.artifact.artifact_id,
            artifact_version=manifest.artifact.artifact_version,
            evidence_id=evidence_id,
            relation_type="source",
            status="active",
            created_by=context.principal_id,
            created_at=now,
        )
        self._session.add(evidence)
        await self._session.flush()
        self._session.add(link)
        await self._session.flush()
        for action, kind, identity, suffix, result in (
            (
                "evidence:create",
                "evidence",
                evidence_id,
                ".evidence",
                _evidence_payload(_evidence_record(evidence)),
            ),
            (
                "artifact_evidence:link",
                "artifact_evidence_link",
                link_id,
                ".link",
                _link_payload(_link_record(link)),
            ),
            (
                self._metadata.action,
                "evaluation_journal_closing",
                self._identity,
                "",
                receipt.model_dump(mode="json"),
            ),
        ):
            await append_change(
                self._session,
                context=context,
                metadata=replace(
                    self._metadata,
                    action=action,
                    idempotency_key=self._metadata.idempotency_key + suffix,
                    policy_versions=context.policy_versions,
                ),
                object_type=kind,
                object_id=identity,
                object_version=1,
                result=result,
                before=None,
                organization_id=s.organization_id,
                workspace_id=s.workspace_id,
            )
        await self._session.flush()
        await self._original()
        await self._manifest(manifest)
        await require_current_actions(self._authorization, self._subject, targets)
        return receipt
