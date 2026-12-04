"""Publish real document responses and their original wire bytes with atomic provenance."""

import base64
import binascii
import hashlib
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid5

from gridcrew_application import (
    ArtifactService,
    AuthorizationService,
    AuthorizationSubject,
    IdempotencyConflict,
    InvalidMutation,
)
from gridcrew_application.gateways import StructuredOutputError, StructuredOutputValidator
from gridcrew_application.task_document_tools import DocumentToolObservation
from gridcrew_application.task_file_tools import FileToolRequest
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.capability_results import CapabilityResultDocument
from gridcrew_contracts.document_connector import DocumentReadOutput
from gridcrew_contracts.document_transport import DocumentTransportDocument
from gridcrew_contracts.task_agent import TaskAgentNestedToolRequest, TaskAgentReceipt
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.capability_outputs import SqlTaskCapabilityOutputs, _Read
from gridcrew_persistence.capability_publication import (
    CapabilityResultOrigin,
    SqlCapabilityResultPublication,
)
from gridcrew_persistence.capability_result_models import SkillRunResult, ToolCallResult
from gridcrew_persistence.document_tool_dispatches import (
    SqlDocumentToolDispatches,
    _CheckedDocument,
    _request,
)
from gridcrew_persistence.document_transport_models import DocumentTransportRecord
from gridcrew_persistence.models import ArtifactEvidenceLink
from gridcrew_persistence.pending_tool_checks import tool_request_identity
from gridcrew_persistence.task_agent_steps import TaskAgentStepSourceRead


class SqlDocumentToolResults(SqlCapabilityResultPublication):
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        dispatches: SqlDocumentToolDispatches,
        authorization: AuthorizationService,
        collector: AuthorizationSubject,
        artifacts: ArtifactService,
        outputs: SqlTaskCapabilityOutputs,
    ) -> None:
        super().__init__(
            sessions,
            authorization,
            collector,
            artifacts,
            publication_key="document-result",
            output_title="M3 document Tool output",
            output_filename="document-result.json",
        )
        self._dispatches, self._outputs = dispatches, outputs
        self._validator = StructuredOutputValidator(
            DocumentReadOutput, schema_key="gridcrew.synthetic.documents.output.v1", max_bytes=98304
        )

    async def _save_raw(
        self, request: FileToolRequest, result_id: UUID, transport_id: UUID, raw: bytes
    ) -> PayloadReference:
        async with self._sessions() as session:
            _, task = await self._collector_context(session, request, result_id)
        artifact = await self._artifacts.create_artifact(
            self._collector,
            workspace_id=task.workspace_id,
            business_key="doc-http-" + transport_id.hex,
            title="M3 document HTTP response",
            idempotency_key=f"document-http:{transport_id}:artifact",
        )

        async def chunks() -> AsyncIterator[bytes]:
            yield raw

        sha = hashlib.sha256(raw).hexdigest()
        upload = await self._artifacts.upload_version(
            self._collector,
            artifact.id,
            filename="document-http.json",
            media_type="application/json",
            chunks=chunks(),
            expected_checksum=sha,
            idempotency_key=f"document-http:{transport_id}:output",
        )
        if (
            upload.state != "committed"
            or upload.actor_id != self._collector.principal_id
            or upload.artifact_version.artifact_id != artifact.id
        ):
            raise InvalidMutation("Document transport needs its actual committed M1 upload")
        pin = PayloadReference(
            artifact_id=artifact.id, artifact_version=upload.artifact_version.version, checksum=sha
        )
        await self._bytes(pin, raw, request)
        return pin

    async def capture(self, observation: DocumentToolObservation) -> TaskAgentReceipt:
        request = _request(observation.dispatch.request)
        async with self._sessions() as session:
            sent = await self._dispatches.recorded(session, observation.dispatch)
        raw = observation.raw_response
        try:
            output = self._validator.validate(raw).value
            content = base64.b64decode(output.content_base64, validate=True)
        except (StructuredOutputError, ValueError, binascii.Error):
            raise InvalidMutation("Document observation has invalid bounded wire content") from None
        if (
            output != observation.output
            or (
                output.request_key,
                output.document_key,
                output.document_version,
                output.checksum,
                output.size_bytes,
            )
            != (
                sent.operation_key,
                sent.parameters.document_key,
                sent.parameters.document_version,
                sent.parameters.expected_checksum,
                len(content),
            )
            or hashlib.sha256(content).hexdigest() != output.checksum
        ):
            raise InvalidMutation("Document observation differs from its actual dispatched request")
        when = observation.observed_at
        if (
            not isinstance(when, datetime)
            or when.tzinfo is None
            or when < sent.dispatched_at
            or when > datetime.now(UTC) + timedelta(seconds=1)
        ):
            raise InvalidMutation("Document observation time differs from its completed HTTP read")
        result_id, transport_id = (
            uuid5(sent.attempt_id, "result"),
            uuid5(sent.attempt_id, "document-transport"),
        )
        raw_pin = await self._save_raw(request, result_id, transport_id, raw)
        raw_link_id = uuid5(transport_id, "raw-link")

        async def verify(session: AsyncSession) -> CapabilityResultOrigin:
            if await self._dispatches.recorded(session, observation.dispatch) != sent:
                raise IdempotencyConflict("Document dispatch changed during observation capture")
            await self._bytes(raw_pin, raw, request)
            return CapabilityResultOrigin(
                kind="tool_call",
                registration_id=sent.registration_id,
                attempt_id=sent.attempt_id,
                task_id=sent.task_id,
                capability=sent.capability,
                request_checksum=sent.request_checksum,
                parameter_checksum=sent.parameter_checksum,
                implementation_digest=sent.implementation_digest,
                output_schema_checksum=sent.output_schema_checksum,
                native_attempt=sent.native_attempt,
                actor_principal_id=sent.actor_principal_id,
                recorded_at=when,
                output=output,
            )

        async def finalize(
            session: AsyncSession,
            doc: CapabilityResultDocument,
            previous: SkillRunResult | ToolCallResult | None,
        ) -> None:
            proof = DocumentTransportDocument(
                result_id=result_id,
                dispatch_id=uuid5(sent.attempt_id, "dispatch"),
                registration_id=sent.registration_id,
                attempt_id=sent.attempt_id,
                task_id=sent.task_id,
                evidence_id=uuid5(result_id, "evidence"),
                raw_link_id=raw_link_id,
                dispatch_checksum=payload_checksum(sent.model_dump(mode="json")),
                raw=raw_pin,
                raw_size_bytes=len(raw),
                output_checksum=doc.output.checksum,
                server_receipt_id=output.receipt_id,
                operation_key=sent.operation_key,
                collector_principal_id=self._collector.principal_id,
                observed_at=when,
            )
            body = proof.model_dump(mode="json")
            row = await session.scalar(
                select(DocumentTransportRecord).where(
                    DocumentTransportRecord.tenant_id == self._collector.tenant_id,
                    DocumentTransportRecord.id == transport_id,
                )
            )
            link = await session.scalar(
                select(ArtifactEvidenceLink).where(
                    ArtifactEvidenceLink.tenant_id == self._collector.tenant_id,
                    ArtifactEvidenceLink.id == raw_link_id,
                )
            )
            if previous is not None:
                if (
                    row is None
                    or link is None
                    or (
                        row.result_id,
                        row.dispatch_id,
                        row.registration_id,
                        row.attempt_id,
                        row.task_id,
                        row.evidence_id,
                        row.raw_artifact_id,
                        row.raw_artifact_version,
                        row.raw_checksum,
                        row.raw_link_id,
                        row.body,
                        row.checksum,
                        row.created_by,
                        row.created_at,
                    )
                    != (
                        result_id,
                        proof.dispatch_id,
                        sent.registration_id,
                        sent.attempt_id,
                        sent.task_id,
                        proof.evidence_id,
                        raw_pin.artifact_id,
                        raw_pin.artifact_version,
                        raw_pin.checksum,
                        raw_link_id,
                        body,
                        payload_checksum(body),
                        self._collector.principal_id,
                        when,
                    )
                ):
                    raise IdempotencyConflict(
                        "Document result lost its original HTTP observation proof"
                    )
                if (
                    link.artifact_id,
                    link.artifact_version,
                    link.evidence_id,
                    link.relation_type,
                    link.status,
                    link.created_by,
                ) != (
                    raw_pin.artifact_id,
                    raw_pin.artifact_version,
                    proof.evidence_id,
                    "supports",
                    "active",
                    self._collector.principal_id,
                ):
                    raise IdempotencyConflict(
                        "Document raw response association differs or was revoked"
                    )
                return
            if row is not None or link is not None:
                raise IdempotencyConflict("Document result cannot adopt orphan HTTP proof")
            session.add(
                ArtifactEvidenceLink(
                    id=raw_link_id,
                    tenant_id=self._collector.tenant_id,
                    artifact_id=raw_pin.artifact_id,
                    artifact_version=raw_pin.artifact_version,
                    evidence_id=proof.evidence_id,
                    relation_type="supports",
                    status="active",
                    created_by=self._collector.principal_id,
                    revoked_by=None,
                    revoked_at=None,
                    created_at=when,
                )
            )
            await session.flush()
            session.add(
                DocumentTransportRecord(
                    id=transport_id,
                    tenant_id=self._collector.tenant_id,
                    result_id=result_id,
                    dispatch_id=proof.dispatch_id,
                    registration_id=sent.registration_id,
                    attempt_id=sent.attempt_id,
                    task_id=sent.task_id,
                    evidence_id=proof.evidence_id,
                    raw_artifact_id=raw_pin.artifact_id,
                    raw_artifact_version=raw_pin.artifact_version,
                    raw_checksum=raw_pin.checksum,
                    raw_link_id=raw_link_id,
                    body=body,
                    checksum=payload_checksum(body),
                    created_by=self._collector.principal_id,
                    created_at=when,
                )
            )
            await session.flush()

        return await self._publish(
            request, verify, extra_artifact_ids=(raw_pin.artifact_id,), finalize=finalize
        )

    async def reuse(self, request: FileToolRequest) -> TaskAgentReceipt | None:
        request = _request(request)
        parent, op_id, _ = tool_request_identity(request)
        c = parent.decision.inputs.context
        async with self._sessions() as session:
            # A missing result returns no authority or data. A present result still
            # requires the full current source and output proof below.
            await self._dispatches._checks._registrations._authorize(session, parent)
            row = await session.scalar(
                select(ToolCallResult)
                .where(
                    ToolCallResult.tenant_id == c.scope.tenant_id,
                    ToolCallResult.registration_id == uuid5(op_id, "registration"),
                    ToolCallResult.task_id == c.owner_id,
                )
                .order_by(ToolCallResult.created_at, ToolCallResult.id)
                .limit(1)
            )
        if row is None:
            return None
        outputs, dispatches = self._outputs, self._dispatches
        checks = dispatches._checks

        def require_binding() -> None:
            if (
                self._outputs is not outputs
                or self._dispatches is not dispatches
                or dispatches._checks is not checks
            ):
                raise InvalidMutation("Document result readers changed during reuse")

        async def read(
            source: TaskAgentStepSourceRead | None = None, states: list[_Read] | None = None
        ) -> tuple[TaskAgentReceipt, _CheckedDocument]:
            checked = (
                await dispatches._check(request)
                if source is None
                else await dispatches._check(request, _source=source, _states=states)
            )
            doc = CapabilityResultDocument.model_validate(row.body)
            receipt = TaskAgentReceipt(
                execution_id=row.id,
                step_key=parent.step.step_key,
                capability=doc.capability,
                output=doc.output,
                evidence_id=row.evidence_id,
                evidence_checksum=row.checksum,
                tool_operations=1,
            )
            await outputs.read_result(request, receipt, _source=source, _states=states)
            return receipt, checked

        async with outputs._validation_scope(parent, checks, require_binding) as scope:
            if scope is None:
                return (await read())[0]
            receipt, checked = await read(scope.read, scope.states)

            async def refresh() -> None:
                async with self._sessions() as session:
                    if isinstance(request, TaskAgentNestedToolRequest):
                        await checks._nested.current(session, request, _source=scope.read)
                    current = await checks._current(session, parent, checked.parent.parameters)
                if (
                    current != checked.parent
                    or await dispatches._check_enrollment(checked.call, current) != checked
                ):
                    raise InvalidMutation("Document result source changed during reuse")

            await scope.finish(refresh)
            return receipt
