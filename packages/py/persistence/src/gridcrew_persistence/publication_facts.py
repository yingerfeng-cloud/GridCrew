"""Read immutable publication registration/send/response facts; never authorize I/O."""

from dataclasses import dataclass
from datetime import timedelta
from uuid import uuid5

from gridcrew_application import IdempotencyConflict, InvalidMutation
from gridcrew_application.capability_identity import (
    capability_operation_id,
    capability_request_hash,
)
from gridcrew_application.gateways import StructuredOutputValidator
from gridcrew_contracts.document_publications import (
    DocumentPublicationIntent,
    DocumentPublicationMissing,
    DocumentPublicationPreview,
    DocumentPublicationReceipt,
    publication_checksum,
)
from gridcrew_contracts.task_agent import TaskAgentStepRequest
from gridcrew_contracts.task_publication_dispatches import (
    PUBLICATION_OPERATION,
    PUBLICATION_SEND_OPERATION,
    TaskPublicationResponseDocument,
    TaskPublicationSendDocument,
)
from gridcrew_contracts.task_publication_results import TaskPublicationResultDocument
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.capability_models import ToolCall
from gridcrew_persistence.models import ActivityOperation


@dataclass(frozen=True, slots=True)
class PhysicalPublicationResult:
    operation: ActivityOperation
    tool: ToolCall
    intent: DocumentPublicationIntent
    preview: DocumentPublicationPreview
    lookup: TaskPublicationSendDocument
    write: TaskPublicationSendDocument
    response: TaskPublicationResponseDocument
    receipt: DocumentPublicationReceipt


class PublicationFacts:
    async def _rows(
        self, session: AsyncSession, request: TaskAgentStepRequest
    ) -> tuple[ActivityOperation | None, ToolCall | None]:
        tenant, operation = request.decision.tenant_id, capability_operation_id(request)
        return (
            await session.get(ActivityOperation, (tenant, operation)),
            await session.scalar(
                select(ToolCall).where(
                    ToolCall.tenant_id == tenant,
                    ToolCall.operation_id == operation,
                )
            ),
        )

    def _original(
        self, operation: ActivityOperation, tool: ToolCall, request: TaskAgentStepRequest
    ) -> tuple[DocumentPublicationIntent, str]:
        c, ref, key = (
            request.decision.inputs.context,
            request.step.capability,
            capability_operation_id(request),
        )
        candidate = request.decision.cognition.decision
        assert candidate is not None
        if (
            (
                operation.tenant_id,
                operation.operation_id,
                operation.task_id,
                operation.operation_type,
                operation.target_type,
                operation.target_id,
                operation.request_hash,
            )
            != (
                c.scope.tenant_id,
                key,
                c.owner_id,
                PUBLICATION_OPERATION,
                "tool",
                ref.object_id,
                capability_request_hash(request),
            )
            or (
                tool.id,
                tool.tenant_id,
                tool.task_id,
                tool.release_id,
                tool.organization_id,
                tool.workspace_id,
                tool.operation_id,
                tool.decision_evidence_id,
                tool.capability_id,
                tool.capability_version,
                tool.request_hash,
                tool.snapshot,
                tool.created_by,
                tool.parent_skill_run_id,
                tool.tool_slot,
                tool.native_request_hash,
            )
            != (
                uuid5(key, "registration"),
                c.scope.tenant_id,
                c.owner_id,
                c.release.object_id,
                c.scope.organization_id,
                c.scope.workspace_id,
                key,
                candidate.evidence_id,
                ref.object_id,
                ref.version,
                capability_request_hash(request),
                request.model_dump(mode="json"),
                c.actor_principal_id,
                None,
                None,
                None,
            )
            or type(operation.attempt_count) is not int
            or not 0 <= operation.attempt_count <= 4
        ):
            raise IdempotencyConflict(
                "Publication differs from its original immutable registration"
            )
        saved = operation.external_receipt or {}
        captured = saved.get("result")
        if captured is None:
            if (
                operation.state
                != ("claimed" if operation.attempt_count == 0 else "outcome_unknown")
                or operation.result_digest is not None
                or operation.completed_run_id is not None
                or operation.outcome_verified_at is not None
            ):
                raise InvalidMutation("Publication has no supported unapplied physical-fact state")
        else:
            result = TaskPublicationResultDocument.model_validate(captured)
            if (
                operation.state,
                operation.result_digest,
                operation.completed_run_id,
                result.registration_operation_id,
                result.registration_id,
                result.request_checksum,
            ) != (
                "applied",
                publication_checksum(result),
                result.write.native.binding.run_id,
                key,
                tool.id,
                capability_request_hash(request),
            ) or operation.outcome_verified_at is None:
                raise InvalidMutation("Publication has no independently captured result state")
        intent = DocumentPublicationIntent.model_validate(saved.get("intent"))
        checksum = saved.get("write_checksum")
        if (
            not isinstance(checksum, str)
            or len(checksum) != 64
            or (
                intent.scope,
                intent.task_id,
                intent.release,
                intent.input_revision,
                intent.input_digest,
                intent.step_key,
                intent.tool,
            )
            != (
                c.scope,
                c.owner_id,
                c.release,
                c.input_revision,
                c.input_digest,
                request.step.step_key,
                ref,
            )
        ):
            raise InvalidMutation("Publication has no exact original write intent")
        return intent, checksum

    def _preview(self, operation: ActivityOperation) -> DocumentPublicationPreview:
        return DocumentPublicationPreview.model_validate(
            (operation.external_receipt or {}).get("preview")
        )

    async def _sends(
        self,
        session: AsyncSession,
        request: TaskAgentStepRequest,
        operation: ActivityOperation,
        intent: DocumentPublicationIntent,
        write_checksum: str,
    ) -> list[
        tuple[
            ActivityOperation, TaskPublicationSendDocument, TaskPublicationResponseDocument | None
        ]
    ]:
        ref = request.approval
        assert ref is not None
        c, key = request.decision.inputs.context, capability_operation_id(request)
        rows = []
        for sequence in range(1, operation.attempt_count + 1):
            identity = uuid5(key, f"publication-send:{sequence}")
            row = await session.get(ActivityOperation, (c.scope.tenant_id, identity))
            if row is None:
                raise InvalidMutation("Publication has a missing physical send fact")
            saved = row.external_receipt or {}
            sent = TaskPublicationSendDocument.model_validate(saved.get("dispatch"))
            if (
                (
                    row.tenant_id,
                    row.operation_id,
                    row.task_id,
                    row.operation_type,
                    row.target_type,
                    row.target_id,
                    row.request_hash,
                    row.first_run_id,
                    row.attempt_count,
                )
                != (
                    c.scope.tenant_id,
                    identity,
                    c.owner_id,
                    PUBLICATION_SEND_OPERATION,
                    "publication",
                    intent.operation_id,
                    publication_checksum(sent),
                    sent.native.binding.run_id,
                    1,
                )
                or (
                    sent.registration_operation_id,
                    sent.publication_operation_id,
                    sent.sequence,
                    sent.request_checksum,
                    sent.intent_checksum,
                    sent.actor_principal_id,
                    sent.approval_id,
                    sent.approval_subject_digest,
                    sent.preparation_checksum,
                    sent.native.binding.run_generation,
                    sent.native.binding.run_id,
                )
                != (
                    key,
                    intent.operation_id,
                    sequence,
                    capability_request_hash(request),
                    intent.checksum,
                    c.actor_principal_id,
                    ref.approval_id,
                    ref.subject_digest,
                    ref.preparation_checksum,
                    c.run_generation,
                    operation.first_run_id,
                )
                or sent.authorized_at >= min(request.execution_deadline, intent.expires_at)
            ):
                raise InvalidMutation(
                    "Publication physical send differs from its original authority"
                )
            response = (
                TaskPublicationResponseDocument.model_validate(saved["response"])
                if "response" in saved
                else None
            )
            if response is None:
                if row.state != "claimed" or row.result_digest is not None:
                    raise InvalidMutation("Unresolved publication send has a fabricated outcome")
            elif (
                response.send_checksum != publication_checksum(sent)
                or response.observed_at < sent.authorized_at
                or row.state != "applied"
                or row.result_digest != publication_checksum(response)
                or row.completed_run_id != sent.native.binding.run_id
            ):
                raise InvalidMutation("Publication response differs from its actual physical send")
            rows.append((row, sent, response))
        for _, sent, response in rows:
            if response is not None:
                self._response(
                    intent, write_checksum, self._preview(operation), sent, response, rows
                )
        return rows

    def _response(
        self,
        intent: DocumentPublicationIntent,
        write_checksum: str,
        preview: DocumentPublicationPreview,
        sent: TaskPublicationSendDocument,
        response: TaskPublicationResponseDocument,
        rows: list[
            tuple[
                ActivityOperation,
                TaskPublicationSendDocument,
                TaskPublicationResponseDocument | None,
            ]
        ],
    ) -> DocumentPublicationMissing | DocumentPublicationReceipt:
        value: DocumentPublicationMissing | DocumentPublicationReceipt
        if response.status == 404:
            value = (
                StructuredOutputValidator(
                    DocumentPublicationMissing,
                    schema_key="gridcrew.publication.absence.v1",
                    max_bytes=8192,
                )
                .validate(response.raw_response)
                .value
            )
        else:
            value = (
                StructuredOutputValidator(
                    DocumentPublicationReceipt,
                    schema_key="gridcrew.publication.receipt.v1",
                    max_bytes=8192,
                )
                .validate(response.raw_response)
                .value
            )
        if (value.operation_id, value.intent_checksum) != (intent.operation_id, intent.checksum):
            raise InvalidMutation("Publication response belongs to a different operation")
        if isinstance(value, DocumentPublicationMissing):
            if sent.phase != "lookup":
                raise InvalidMutation("Only a real lookup may report publication absence")
            return value
        approval = next((s for _, s, _ in rows if s.phase == "write"), None)
        if (
            approval is None
            or (
                value.write_checksum,
                value.preview_receipt_id,
                value.preview_checksum,
                value.approval_id,
                value.approval_subject_digest,
                value.publication_key,
                value.version,
                value.checksum,
                value.media_type,
                value.size_bytes,
            )
            != (
                write_checksum,
                preview.receipt_id,
                publication_checksum(preview),
                sent.approval_id,
                sent.approval_subject_digest,
                intent.parameters.publication_key,
                intent.parameters.expected_version + 1,
                intent.parameters.source.checksum,
                intent.media_type,
                intent.size_bytes,
            )
            or not approval.authorized_at - timedelta(seconds=1)
            <= value.committed_at
            <= response.observed_at + timedelta(seconds=1)
        ):
            raise InvalidMutation("Publication receipt has no matching actual write authorization")
        return value

    async def physical_result(
        self, session: AsyncSession, request: TaskAgentStepRequest
    ) -> PhysicalPublicationResult | None:
        """Read the original physical graph without pretending a delivery is a write Activity."""
        operation, tool = await self._rows(session, request)
        if operation is None or tool is None:
            raise InvalidMutation("Publication has no original registration")
        intent, checksum = self._original(operation, tool, request)
        rows = await self._sends(session, request, operation, intent, checksum)
        write = next((s for _, s, _ in rows if s.phase == "write"), None)
        if write is None:
            return None
        lookup = next(
            ((s, response) for _, s, response in rows if s.sequence == write.sequence - 1), None
        )
        if (
            lookup is None
            or lookup[0].phase != "lookup"
            or lookup[0].native != write.native
            or (lookup[1] is None or lookup[1].status != 404)
        ):
            raise InvalidMutation("Publication result lacks its actual preceding absence response")
        for _, sent, response in rows:
            if response is not None and response.status == 200:
                value = self._response(
                    intent, checksum, self._preview(operation), sent, response, rows
                )
                assert isinstance(value, DocumentPublicationReceipt)
                return PhysicalPublicationResult(
                    operation,
                    tool,
                    intent,
                    self._preview(operation),
                    lookup[0],
                    write,
                    response,
                    value,
                )
        return None
