"""Immutable complete result facts and private Evidence in one local transaction."""

from dataclasses import replace
from datetime import UTC, datetime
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
from gridcrew_application import evaluation_result_correction as correction
from gridcrew_application.artifacts import ARTIFACT_OPERATION_NAMESPACE, ArtifactUploadRecord
from gridcrew_application.evaluation_case_judgments import case_judgment_verifier_checksum
from gridcrew_application.evaluation_journal_archives import journal_node_identity
from gridcrew_application.evaluation_observers import pinned_evaluation_rules
from gridcrew_application.evaluation_results import (
    StoredEvaluationResult,
    result_id,
    result_request_hash,
    validate_result_source,
)
from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord
from gridcrew_application.policy import Action
from gridcrew_contracts.assembly import AssetScopeContract, PayloadReference
from gridcrew_contracts.evaluation_adjudications import EvaluationRunJudgment
from gridcrew_contracts.evaluation_journal_closings import JournalArchiveReference
from gridcrew_contracts.evaluation_results import (
    RESULT_KIND,
    RESULT_NAMESPACE,
    RESULT_SOURCE,
    CaptureEvaluationResult,
    EvaluationResultDocument,
    EvaluationResultReceipt,
    ResultRoundChecksums,
    ResultSegmentReferences,
)
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.artifacts import _evidence_payload, _evidence_record, _upload_record
from gridcrew_persistence.change_log import append_change, lock_idempotency, replay_result
from gridcrew_persistence.evaluation_result_models import (
    EvaluationCaseResult,
    EvaluationResult,
    EvaluationRoundResult,
)
from gridcrew_persistence.evaluation_run_models import EvaluationRun
from gridcrew_persistence.models import ArtifactUpload, Evidence
from gridcrew_persistence.selected_permissions import require_current_actions
from gridcrew_persistence.source_intents import bound_operation_key


class SqlEvaluationResults:
    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], authorization: AuthorizationService
    ) -> None:
        self._sessions, self._authorization = sessions, authorization

    async def _round_upload(
        self,
        tenant: UUID,
        collector: UUID,
        operation: UUID,
    ) -> ArtifactUploadRecord | None:
        async with self._sessions() as session:
            row = await session.scalar(
                select(ArtifactUpload).where(
                    ArtifactUpload.tenant_id == tenant,
                    ArtifactUpload.actor_id == collector,
                    ArtifactUpload.operation_id == operation,
                )
            )
            if row is None or row.state == "pending_storage":
                return None
            if row.state != "committed":
                raise InvalidMutation("Original round upload did not commit")
            return await _upload_record(session, row)

    async def find_round(
        self, scope: AssetScopeContract, collector: UUID, collection: UUID, node: str
    ) -> JournalArchiveReference | None:
        """Locate the original immutable upload; the result service then reads it through M1."""
        key = journal_node_identity(collection, node)
        bound = bound_operation_key(
            scope.tenant_id,
            collector,
            Action.ARTIFACT_CREATE_VERSION.value,
            f"eval-journal:{key}:version",
        )
        operation = uuid5(ARTIFACT_OPERATION_NAMESPACE, bound)
        upload = await self._round_upload(scope.tenant_id, collector, operation)
        if upload is None:
            return None
        artifact, version, evidence = upload.artifact, upload.artifact_version, upload.evidence
        if (
            (
                artifact.tenant_id,
                artifact.organization_id,
                artifact.workspace_id,
                artifact.business_key,
            )
            != (scope.tenant_id, scope.organization_id, scope.workspace_id, "eval-journal-" + key)
            or (upload.actor_id, version.created_by, evidence.actor_id) != (collector,) * 3
            or (artifact.status, upload.filename, evidence.source)
            != ("active", "evaluation-journal-source.json", upload.filename)
            or (evidence.tenant_id, evidence.organization_id, evidence.workspace_id)
            != (scope.tenant_id, scope.organization_id, scope.workspace_id)
            or (evidence.source_kind, evidence.verification_status) != ("user_upload", "verified")
            or (version.artifact_id, version.storage_status, version.media_type)
            != (artifact.id, "available", "application/json")
            or version.size_bytes < 1
            or (evidence.request_id, evidence.checksum) != (str(operation), version.checksum)
        ):
            raise InvalidMutation("Saved round upload differs from its original scoped operation")
        return JournalArchiveReference(
            artifact=PayloadReference(
                artifact_id=artifact.id, artifact_version=version.version, checksum=version.checksum
            ),
            upload_evidence_id=evidence.id,
            uploaded_by=collector,
            size_bytes=version.size_bytes,
        )

    async def _load(
        self, session: AsyncSession, tenant: UUID, identity: UUID
    ) -> StoredEvaluationResult | None:
        row = await session.get(EvaluationResult, identity)
        if row is None or row.tenant_id != tenant:
            return None
        cases = (
            await session.scalars(
                select(EvaluationCaseResult)
                .where(
                    EvaluationCaseResult.tenant_id == tenant,
                    EvaluationCaseResult.result_id == identity,
                )
                .order_by(EvaluationCaseResult.round_number, EvaluationCaseResult.case_id)
            )
        ).all()
        rounds = (
            await session.scalars(
                select(EvaluationRoundResult)
                .where(
                    EvaluationRoundResult.tenant_id == tenant,
                    EvaluationRoundResult.result_id == identity,
                )
                .order_by(EvaluationRoundResult.round_number)
            )
        ).all()
        try:
            document = EvaluationResultDocument.model_validate(row.document)
            judgment = EvaluationRunJudgment.model_validate(
                {
                    **row.summary,
                    "cases": [v.body for v in cases],
                    "rounds": [v.body for v in rounds],
                }
            )
            receipt = EvaluationResultReceipt(
                document=document,
                evidence_id=row.evidence_id,
                evidence_checksum=row.document_checksum,
            )
        except ValueError as error:
            raise InvalidMutation("Stored evaluation result is incomplete or malformed") from error
        if (
            (
                row.id,
                row.tenant_id,
                row.organization_id,
                row.workspace_id,
                row.run_id,
                row.run_checksum,
                row.journal_collection_id,
                row.result_checksum,
                row.status,
                row.created_by,
                row.created_at,
                row.publication_qualification,
            )
            != (
                document.result_id,
                document.scope.tenant_id,
                document.scope.organization_id,
                document.scope.workspace_id,
                document.run_id,
                document.run_checksum,
                document.journal_collection_id,
                document.result_checksum,
                document.status,
                document.created_by,
                document.created_at,
                document.publication_qualification,
            )
            or row.id != uuid5(RESULT_NAMESPACE, f"{tenant}/{row.created_by}/{row.request_key}")
            or row.evidence_id != uuid5(row.id, "evidence")
            or row.request_hash
            != result_request_hash(
                CaptureEvaluationResult(
                    run_id=document.run_id,
                    journal_collection_id=document.journal_collection_id,
                    source_windows=document.source_windows,
                )
            )
            or row.document_checksum != payload_checksum(document.model_dump(mode="json"))
            or document.result_checksum != payload_checksum(judgment.model_dump(mode="json"))
            or row.summary != judgment.model_dump(mode="json", exclude={"cases", "rounds"})
            or (judgment.run_id, judgment.run_checksum, judgment.verifier_checksum, judgment.status)
            != (document.run_id, document.run_checksum, document.verifier_checksum, document.status)
        ):
            raise InvalidMutation("Stored evaluation result header or summary was altered")
        for case, value in zip(cases, judgment.cases, strict=True):
            if (
                case.tenant_id,
                case.result_id,
                case.run_id,
                case.round_number,
                case.case_id,
                case.task_id,
                case.status,
                case.checksum,
            ) != (
                tenant,
                identity,
                value.run_id,
                value.round_number,
                value.case_id,
                value.task_id,
                value.status,
                payload_checksum(value.model_dump(mode="json")),
            ):
                raise InvalidMutation(
                    "Stored case result differs from its original assignment/body"
                )
        for round_row, round_value in zip(rounds, judgment.rounds, strict=True):
            if (
                round_row.tenant_id,
                round_row.result_id,
                round_row.run_id,
                round_row.round_number,
                round_row.status,
                round_row.checksum,
            ) != (
                tenant,
                identity,
                document.run_id,
                round_value.round_number,
                round_value.status,
                payload_checksum(round_value.model_dump(mode="json")),
            ):
                raise InvalidMutation("Stored round result differs from its original body")
        return StoredEvaluationResult(receipt, judgment, row.request_hash)

    async def get(self, tenant: UUID, identity: UUID) -> StoredEvaluationResult | None:
        async with self._sessions() as session:
            return await self._load(session, tenant, identity)

    async def _context(
        self, subject: AuthorizationSubject, record: EvaluationRunReadRecord
    ) -> ActorContext:
        scope = record.snapshot.scope
        targets = tuple(
            (
                AuthorizationRequest(
                    action.value,
                    "evaluation_run",
                    record.snapshot.run_id,
                    ResourceScope(scope.tenant_id, scope.organization_id, scope.workspace_id),
                ),
                ResourceAttributes(record.receipt.created_by, "active"),
            )
            for action in (Action.EVALUATION_READ, Action.EVALUATION_RUN)
        )
        return await require_current_actions(
            self._authorization,
            subject,
            (
                *targets,
                (
                    AuthorizationRequest(
                        Action.EVIDENCE_CREATE.value,
                        "evidence",
                        None,
                        ResourceScope(scope.tenant_id, scope.organization_id, scope.workspace_id),
                    ),
                    ResourceAttributes(subject.principal_id, "active"),
                ),
            ),
        )

    async def _original(self, session: AsyncSession, record: EvaluationRunReadRecord) -> None:
        row = await session.get(EvaluationRun, record.snapshot.run_id)
        if row is None or (
            row.tenant_id,
            row.organization_id,
            row.workspace_id,
            row.checksum,
            row.requested_by,
            row.snapshot,
        ) != (
            record.snapshot.scope.tenant_id,
            record.snapshot.scope.organization_id,
            record.snapshot.scope.workspace_id,
            record.receipt.checksum,
            record.receipt.created_by,
            record.snapshot.model_dump(mode="json"),
        ):
            raise InvalidMutation(
                "Evaluation result's original Run changed in its write transaction"
            )

    async def _closing(
        self,
        session: AsyncSession,
        request: CaptureEvaluationResult,
        record: EvaluationRunReadRecord,
    ) -> None:
        evidence = await session.get(Evidence, uuid5(request.journal_collection_id, "evidence"))
        scope = record.snapshot.scope
        receipt = None if evidence is None else evidence.verification_details.get("receipt")
        if (
            evidence is None
            or (
                evidence.tenant_id,
                evidence.organization_id,
                evidence.workspace_id,
                evidence.source_kind,
                evidence.verification_status,
                evidence.schema_version,
            )
            != (
                scope.tenant_id,
                scope.organization_id,
                scope.workspace_id,
                "evaluation_journal_closing_v1",
                "verified",
                1,
            )
            or not isinstance(receipt, dict)
            or (receipt.get("collection_id"), receipt.get("run_id"), receipt.get("run_checksum"))
            != (str(request.journal_collection_id), str(request.run_id), record.receipt.checksum)
        ):
            raise InvalidMutation(
                "Evaluation result requires its original protected journal closing"
            )

    async def save(
        self,
        subject: AuthorizationSubject,
        request: CaptureEvaluationResult,
        key: str,
        record: EvaluationRunReadRecord,
        judgment: EvaluationRunJudgment,
        started_at: datetime,
        observed_at: datetime,
        *,
        segments: ResultSegmentReferences | None = None,
        source_round_checksums: ResultRoundChecksums | None = None,
    ) -> StoredEvaluationResult:
        identity = result_id(subject, key)
        request = CaptureEvaluationResult.model_validate(request.model_dump())
        judgment = EvaluationRunJudgment.model_validate(judgment.model_dump())
        s = record.snapshot
        if (s.scope.tenant_id, s.run_id) != (subject.tenant_id, request.run_id):
            raise InvalidMutation("Evaluation result capture belongs to another tenant or Run")
        amendment = None
        if (
            s.run_id == correction.RUN
            and judgment.verifier_checksum != correction.ORIGINAL_CASE_VERIFIER
        ):
            amendment = correction.correction_for(record, pinned_evaluation_rules(usage_based=True))
            if (
                amendment is None
                or identity != correction.RESULT
                or key != correction.KEY
                or request.journal_collection_id != correction.CLOSING
                or segments is None
                or judgment.verifier_checksum != case_judgment_verifier_checksum(usage_based=True)
            ):
                raise InvalidMutation("Evaluation result differs from the authorized correction")
        context = await self._context(subject, record)
        metadata = MutationMetadata(
            "evaluation:result_collect",
            f"evaluation-result:{identity}",
            result_request_hash(request),
            context.policy_versions,
        )
        async with self._sessions() as session, session.begin():
            await lock_idempotency(session, context, metadata)
            await self._original(session, record)
            await self._closing(session, request, record)
            replay = await replay_result(session, context, metadata, "evaluation_result")
            existing = await self._load(session, subject.tenant_id, identity)
            if replay is not None or existing is not None:
                if (
                    existing is None
                    or replay != existing.receipt.model_dump(mode="json")
                    or (existing.request_hash != metadata.request_digest)
                ):
                    raise IdempotencyConflict("Evaluation result original atomic receipt differs")
                validate_result_source(record, existing)
                await self._context(subject, record)
                return existing
            now = datetime.now(UTC)
            document = EvaluationResultDocument(
                result_id=identity,
                scope=s.scope,
                run_id=s.run_id,
                run_checksum=record.receipt.checksum,
                candidate=s.candidate,
                dependency_checksum=s.dependency_checksum,
                suite_id=s.suite_id,
                suite_version=s.suite_version,
                suite_checksum=s.suite_checksum,
                dataset=s.dataset,
                rules_checksum=payload_checksum(s.rules.model_dump(mode="json")),
                correction=amendment,
                configuration_checksum=s.configuration_checksum,
                journal_collection_id=request.journal_collection_id,
                segments=segments,
                source_round_checksums=source_round_checksums,
                source_windows=request.source_windows,
                verifier_checksum=judgment.verifier_checksum,
                result_checksum=payload_checksum(judgment.model_dump(mode="json")),
                status=judgment.status,
                collection_started_at=started_at,
                observed_at=observed_at,
                created_at=now,
                created_by=subject.principal_id,
            )
            receipt = EvaluationResultReceipt(
                document=document,
                evidence_id=uuid5(identity, "evidence"),
                evidence_checksum=payload_checksum(document.model_dump(mode="json")),
            )
            stored = StoredEvaluationResult(receipt, judgment, metadata.request_digest)
            validate_result_source(record, stored)
            row = EvaluationResult(
                id=identity,
                tenant_id=s.scope.tenant_id,
                organization_id=s.scope.organization_id,
                workspace_id=s.scope.workspace_id,
                run_id=s.run_id,
                run_checksum=document.run_checksum,
                journal_collection_id=request.journal_collection_id,
                request_key=key,
                request_hash=metadata.request_digest,
                result_checksum=document.result_checksum,
                document_checksum=receipt.evidence_checksum,
                document=document.model_dump(mode="json"),
                summary=judgment.model_dump(mode="json", exclude={"cases", "rounds"}),
                status=judgment.status,
                publication_qualification="not_issued",
                evidence_id=receipt.evidence_id,
                created_by=subject.principal_id,
                created_at=now,
            )
            evidence = Evidence(
                id=receipt.evidence_id,
                tenant_id=s.scope.tenant_id,
                organization_id=s.scope.organization_id,
                workspace_id=s.scope.workspace_id,
                source_kind=RESULT_KIND,
                source=RESULT_SOURCE,
                request_id=str(identity),
                service_or_model_version=document.verifier_checksum,
                data_time=now,
                checksum=receipt.evidence_checksum,
                verification_status="verified",
                verification_details=document.model_dump(mode="json"),
                schema_version=1,
                actor_id=context.principal_id,
                correlation_id=context.correlation_id,
                trace_id=context.trace_id,
                created_at=now,
            )
            session.add(evidence)
            session.add(row)
            await session.flush()
            for value in judgment.cases:
                session.add(
                    EvaluationCaseResult(
                        tenant_id=s.scope.tenant_id,
                        result_id=identity,
                        run_id=value.run_id,
                        round_number=value.round_number,
                        case_id=value.case_id,
                        task_id=value.task_id,
                        body=value.model_dump(mode="json"),
                        status=value.status,
                        checksum=payload_checksum(value.model_dump(mode="json")),
                    )
                )
            for round_value in judgment.rounds:
                session.add(
                    EvaluationRoundResult(
                        tenant_id=s.scope.tenant_id,
                        result_id=identity,
                        run_id=s.run_id,
                        round_number=round_value.round_number,
                        body=round_value.model_dump(mode="json"),
                        status=round_value.status,
                        checksum=payload_checksum(round_value.model_dump(mode="json")),
                    )
                )
            context = await self._context(subject, record)
            for action, kind, object_id, suffix, payload in (
                (
                    "evidence:create",
                    "evidence",
                    evidence.id,
                    ".evidence",
                    _evidence_payload(_evidence_record(evidence)),
                ),
                (
                    metadata.action,
                    "evaluation_result",
                    identity,
                    "",
                    receipt.model_dump(mode="json"),
                ),
            ):
                await append_change(
                    session,
                    context=context,
                    metadata=replace(
                        metadata,
                        action=action,
                        idempotency_key=metadata.idempotency_key + suffix,
                        policy_versions=context.policy_versions,
                    ),
                    object_type=kind,
                    object_id=object_id,
                    object_version=1,
                    result=payload,
                    before=None,
                    organization_id=s.scope.organization_id,
                    workspace_id=s.scope.workspace_id,
                )
            await session.flush()
            await self._original(session, record)
            await self._closing(session, request, record)
            await self._context(subject, record)
            return stored
