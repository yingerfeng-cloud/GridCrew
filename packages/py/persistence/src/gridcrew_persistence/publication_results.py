"""Capture actual publication wire/output via M1 and independent atomic Evidence.

Capture is allowed for late physical facts. It never authorizes another HTTP send,
returns a current-execution permit or changes the enterprise Task lifecycle.
"""

import hashlib
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from uuid import uuid5

from gridcrew_application import (
    ArtifactService,
    AuthorizationService,
    AuthorizationSubject,
    IdempotencyConflict,
    InvalidMutation,
    MutationMetadata,
)
from gridcrew_application.capability_identity import capability_operation_id
from gridcrew_application.document_publications import PublicationObservation
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.document_publications import publication_checksum
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.task_agent import TaskAgentReceipt, TaskAgentStepRequest
from gridcrew_contracts.task_publication_results import (
    PUBLICATION_RESULT_KIND,
    PUBLICATION_RESULT_SOURCE,
    TaskPublicationResultDocument,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.capability_publication import SqlCapabilityResultPublication
from gridcrew_persistence.change_log import append_change
from gridcrew_persistence.models import ArtifactEvidenceLink, Evidence, Task
from gridcrew_persistence.publication_result_reader import SqlPublicationResultReader
from gridcrew_persistence.task_agent_approval_documents import load_approval_document
from gridcrew_persistence.task_publication_dispatches import SqlTaskPublicationDispatches


class SqlPublicationResults(SqlCapabilityResultPublication):
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        store: SqlTaskPublicationDispatches,
        authorization: AuthorizationService,
        collector: AuthorizationSubject,
        artifacts: ArtifactService,
        reader: SqlPublicationResultReader,
    ) -> None:
        super().__init__(
            sessions,
            authorization,
            collector,
            artifacts,
            publication_key="publication-result",
            output_title="M3 publication result",
            output_filename="publication-result.json",
        )
        self.store, self.reader = store, reader

    async def preflight(self, request: TaskAgentStepRequest) -> None:
        async with self._sessions() as session:
            await self._collector_context(
                session, request, uuid5(capability_operation_id(request), "registration")
            )

    async def _save(self, request: TaskAgentStepRequest, kind: str, raw: bytes) -> PayloadReference:
        key = uuid5(capability_operation_id(request), "registration")
        async with self._sessions() as session:
            _, task = await self._collector_context(session, request, key)
        artifact = await self._artifacts.create_artifact(
            self._collector,
            workspace_id=task.workspace_id,
            business_key=f"publication-{kind}-{key.hex}",
            title=f"M3 publication {kind}",
            idempotency_key=f"publication-result:{key}:{kind}:artifact",
        )

        async def chunks() -> AsyncIterator[bytes]:
            yield raw

        sha = hashlib.sha256(raw).hexdigest()
        uploaded = await self._artifacts.upload_version(
            self._collector,
            artifact.id,
            filename=f"publication-{kind}.json",
            media_type="application/json",
            chunks=chunks(),
            expected_checksum=sha,
            idempotency_key=f"publication-result:{key}:{kind}:version",
        )
        if (
            uploaded.state != "committed"
            or uploaded.actor_id != self._collector.principal_id
            or uploaded.artifact_version.artifact_id != artifact.id
        ):
            raise InvalidMutation("Publication result requires its actual committed M1 upload")
        pin = PayloadReference(
            artifact_id=artifact.id,
            artifact_version=uploaded.artifact_version.version,
            checksum=sha,
        )
        await self._bytes(pin, raw, request)
        return pin

    async def _captured(
        self, request: TaskAgentStepRequest, document: TaskPublicationResultDocument
    ) -> TaskAgentReceipt:
        if document.collector_principal_id != self._collector.principal_id:
            raise IdempotencyConflict("Publication result has another original collector")
        async with self._sessions() as session:
            physical = await self.reader._facts(session, request, document)
            await self._collector_context(
                session,
                request,
                document.registration_id,
                document.output.artifact_id,
                extra_artifact_ids=(document.raw.artifact_id,),
            )
        await self._bytes(document.raw, physical.response.raw_response, request)
        await self._bytes(
            document.output, assembly_bytes(document.receipt.model_dump(mode="json")), request
        )
        async with self._sessions() as session:
            await self.reader._facts(session, request, document)
            await self._collector_context(
                session,
                request,
                document.registration_id,
                document.output.artifact_id,
                extra_artifact_ids=(document.raw.artifact_id,),
            )
        return document.task_receipt()

    async def existing(self, request: TaskAgentStepRequest) -> TaskAgentReceipt | None:
        await self.preflight(request)
        async with self._sessions() as session:
            operation, _ = await self.store._rows(session, request)
            previous = (
                (operation.external_receipt or {}).get("result") if operation is not None else None
            )
        if previous is None:
            return None
        return await self._captured(request, TaskPublicationResultDocument.model_validate(previous))

    async def capture(
        self, request: TaskAgentStepRequest, observed: PublicationObservation
    ) -> TaskAgentReceipt:
        request = TaskAgentStepRequest.model_validate(request.model_dump())
        await self.preflight(request)
        async with self._sessions() as session:
            physical = await self.store.physical_result(session, request)
            if physical is None or (
                observed.intent,
                observed.value,
                observed.raw_response,
                observed.observed_at,
            ) != (
                physical.intent,
                physical.receipt,
                physical.response.raw_response,
                physical.response.observed_at,
            ):
                raise InvalidMutation(
                    "Publication result has no matching actual persisted response"
                )
            previous = (physical.operation.external_receipt or {}).get("result")
            task = await session.scalar(
                select(Task).where(
                    Task.tenant_id == request.decision.tenant_id,
                    Task.id == request.decision.task_id,
                )
            )
            if task is None or request.approval is None:
                raise InvalidMutation("Publication result needs its original approved Task")
            approval, _ = await load_approval_document(
                session, task, request.approval.preparation_operation_id
            )
            preview = next(
                (s.preview for s in approval.subject.steps if s.step_key == request.step.step_key),
                None,
            )
            if preview is None or preview.evidence_checksum != publication_checksum(
                physical.preview
            ):
                raise InvalidMutation(
                    "Publication result differs from its original protected preview"
                )
        if previous is not None:
            return await self._captured(
                request, TaskPublicationResultDocument.model_validate(previous)
            )
        raw = await self._save(request, "raw", observed.raw_response)
        output = await self._save(
            request, "output", assembly_bytes(physical.receipt.model_dump(mode="json"))
        )
        document = TaskPublicationResultDocument(
            registration_operation_id=physical.operation.operation_id,
            registration_id=physical.tool.id,
            request_checksum=physical.tool.request_hash,
            intent=physical.intent,
            lookup=physical.lookup,
            write=physical.write,
            preview=preview,
            receipt=physical.receipt,
            raw=raw,
            output=output,
            body_bytes=len(observed.raw_response),
            collector_principal_id=self._collector.principal_id,
            received_at=observed.observed_at,
        )
        c = request.decision.inputs.context
        async with self._sessions() as session, session.begin():
            await self.store._lock(session, request)
            current = await self.store.physical_result(session, request)
            if current is None or (
                current.intent,
                current.lookup,
                current.write,
                current.response,
                current.receipt,
            ) != (
                physical.intent,
                physical.lookup,
                physical.write,
                physical.response,
                physical.receipt,
            ):
                raise IdempotencyConflict("Publication physical source changed during M1 upload")
            old = (current.operation.external_receipt or {}).get("result")
            if old is not None:
                if TaskPublicationResultDocument.model_validate(old) != document:
                    raise IdempotencyConflict("Concurrent publication result differs")
            else:
                if await session.get(Evidence, document.evidence_id) is not None:
                    raise IdempotencyConflict("Publication result has orphaned Evidence")
                context, task = await self._collector_context(
                    session,
                    request,
                    document.registration_id,
                    output.artifact_id,
                    extra_artifact_ids=(raw.artifact_id,),
                )
                await self._bytes(raw, observed.raw_response, request)
                await self._bytes(
                    output, assembly_bytes(document.receipt.model_dump(mode="json")), request
                )
                context, task = await self._collector_context(
                    session,
                    request,
                    document.registration_id,
                    output.artifact_id,
                    extra_artifact_ids=(raw.artifact_id,),
                )
                session.add(
                    Evidence(
                        id=document.evidence_id,
                        tenant_id=c.scope.tenant_id,
                        organization_id=task.organization_id,
                        workspace_id=task.workspace_id,
                        source_kind=PUBLICATION_RESULT_KIND,
                        source=PUBLICATION_RESULT_SOURCE,
                        request_id=str(document.registration_id),
                        service_or_model_version=document.receipt.service_version,
                        data_time=document.receipt.committed_at,
                        checksum=publication_checksum(document),
                        verification_status="verified",
                        verification_details=document.model_dump(mode="json"),
                        schema_version=1,
                        actor_id=self._collector.principal_id,
                        correlation_id=str(c.correlation_id),
                        trace_id=c.correlation_id.hex,
                    )
                )
                await session.flush()
                for kind, pin in (("raw", raw), ("output", output)):
                    identity = uuid5(document.registration_id, f"publication-{kind}-link")
                    if await session.get(ArtifactEvidenceLink, identity) is not None:
                        raise IdempotencyConflict(
                            "Publication result has an orphaned Artifact link"
                        )
                    session.add(
                        ArtifactEvidenceLink(
                            id=identity,
                            tenant_id=c.scope.tenant_id,
                            artifact_id=pin.artifact_id,
                            artifact_version=pin.artifact_version,
                            evidence_id=document.evidence_id,
                            relation_type="publication_result_" + kind,
                            status="active",
                            created_by=self._collector.principal_id,
                        )
                    )
                current.operation.external_receipt = {
                    **(current.operation.external_receipt or {}),
                    "result": document.model_dump(mode="json"),
                }
                current.operation.result_digest = publication_checksum(document)
                current.operation.state, current.operation.completed_run_id = (
                    "applied",
                    document.write.native.binding.run_id,
                )
                current.operation.outcome_verified_at = datetime.now(UTC)
                await append_change(
                    session,
                    context=context,
                    metadata=MutationMetadata(
                        action="tool_call:publication_result_captured",
                        idempotency_key=f"publication-result:{document.registration_id}:capture",
                        request_digest=document.request_checksum,
                        policy_versions=context.policy_versions,
                    ),
                    object_type="tool_call",
                    object_id=document.registration_id,
                    object_version=1,
                    result={
                        "id": str(document.registration_id),
                        "evidence_id": str(document.evidence_id),
                        "output_checksum": document.output.checksum,
                    },
                    before=None,
                    organization_id=c.scope.organization_id,
                    workspace_id=c.scope.workspace_id,
                )
        return await self._captured(request, document)
