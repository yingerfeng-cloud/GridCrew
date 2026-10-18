"""Fenced physical lookup/PUT facts, sharing the original four-operation Task budget.

No query schedules work. Only a current Tool Activity can obtain a send; response
capture preserves late physical facts and never changes the enterprise Task state.
"""

import base64
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import uuid5

from gridcrew_application import (
    AuthorizationSubject,
    IdempotencyConflict,
    InvalidMutation,
    MutationMetadata,
)
from gridcrew_application.capability_identity import (
    capability_operation_id,
    capability_request_hash,
)
from gridcrew_application.document_publications import (
    PublicationObservation,
    PublicationPermit,
    PublicationPhase,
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
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.capability_models import ToolCall
from gridcrew_persistence.change_log import append_change
from gridcrew_persistence.models import ActivityOperation
from gridcrew_persistence.publication_write_checks import (
    CheckedPublicationWrite,
    SqlPublicationWriteChecks,
)
from gridcrew_persistence.tool_operation_budget import used_tool_operations


class SqlTaskPublicationDispatches:
    def __init__(self, checks: SqlPublicationWriteChecks) -> None:
        self.checks, self.sessions = checks, checks.sessions

    async def _lock(self, session: AsyncSession, request: TaskAgentStepRequest) -> None:
        c = request.decision.inputs.context
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
            {"key": f"capability-attempt-task:{c.scope.tenant_id}:{c.owner_id}"},
        )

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
        if (
            operation.state != ("claimed" if operation.attempt_count == 0 else "outcome_unknown")
            or operation.result_digest is not None
            or operation.completed_run_id is not None
            or operation.outcome_verified_at is not None
        ):
            raise InvalidMutation("Publication has no supported unapplied physical-fact state")
        saved = operation.external_receipt or {}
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

    async def prepare(self, request: TaskAgentStepRequest) -> CheckedPublicationWrite:
        request = TaskAgentStepRequest.model_validate(request.model_dump())
        async with self.sessions() as session:
            await self.checks.current(session, request, "write")
        c, ref, key = (
            request.decision.inputs.context,
            request.step.capability,
            capability_operation_id(request),
        )
        candidate = request.decision.cognition.decision
        assert candidate is not None
        async with self.sessions() as session, session.begin():
            await self._lock(session, request)
            checked = await self.checks.current(session, request, "write")
            operation, tool = await self._rows(session, request)
            if operation is not None or tool is not None:
                if (
                    operation is None
                    or tool is None
                    or self._original(operation, tool, request)
                    != (checked.intent, checked.write_checksum)
                ):
                    raise IdempotencyConflict("Publication registration has conflicting facts")
                if (self._preview(operation), operation.first_run_id) != (
                    checked.permit.preview,
                    checked.approved.binding.run_id,
                ):
                    raise IdempotencyConflict("Publication registration has a different preview")
                return checked
            session.add(
                ActivityOperation(
                    tenant_id=c.scope.tenant_id,
                    operation_id=key,
                    task_id=c.owner_id,
                    operation_type=PUBLICATION_OPERATION,
                    target_type="tool",
                    target_id=ref.object_id,
                    request_hash=capability_request_hash(request),
                    state="claimed",
                    first_run_id=checked.approved.binding.run_id,
                    attempt_count=0,
                    external_receipt={
                        "intent": checked.intent.model_dump(mode="json"),
                        "write_checksum": checked.write_checksum,
                        "preview": checked.permit.preview.model_dump(mode="json")
                        if checked.permit.preview is not None
                        else None,
                    },
                )
            )
            await session.flush()
            session.add(
                ToolCall(
                    id=uuid5(key, "registration"),
                    tenant_id=c.scope.tenant_id,
                    task_id=c.owner_id,
                    release_id=c.release.object_id,
                    organization_id=c.scope.organization_id,
                    workspace_id=c.scope.workspace_id,
                    operation_id=key,
                    decision_evidence_id=candidate.evidence_id,
                    capability_id=ref.object_id,
                    capability_version=ref.version,
                    request_hash=capability_request_hash(request),
                    snapshot=request.model_dump(mode="json"),
                    created_by=c.actor_principal_id,
                    created_at=datetime.now(UTC),
                    parent_skill_run_id=None,
                    tool_slot=None,
                    native_request_hash=None,
                )
            )
            await self._audit(session, request, checked.permit, "registered", key, {})
        return checked

    async def _audit(
        self,
        session: AsyncSession,
        request: TaskAgentStepRequest,
        permit: PublicationPermit,
        phase: str,
        identity: object,
        result: dict[str, object],
    ) -> None:
        c, key = request.decision.inputs.context, capability_operation_id(request)
        await append_change(
            session,
            context=permit.context,
            metadata=MutationMetadata(
                action="tool_call:publication_" + phase,
                idempotency_key=f"publication:{key}:{phase}:{identity}",
                request_digest=capability_request_hash(request),
                policy_versions=permit.context.policy_versions,
            ),
            object_type="tool_call",
            object_id=uuid5(key, "registration"),
            object_version=1,
            result={"operation_id": str(key), **result},
            before=None,
            organization_id=c.scope.organization_id,
            workspace_id=c.scope.workspace_id,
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

    async def require(
        self,
        request: TaskAgentStepRequest,
        subject: AuthorizationSubject,
        intent: DocumentPublicationIntent,
        phase: PublicationPhase,
    ) -> PublicationPermit:
        async with self.sessions() as session:
            checked = await self.checks.current(session, request, phase)
            operation, tool = await self._rows(session, request)
            if (
                operation is None
                or tool is None
                or self._original(operation, tool, request)
                != (checked.intent, checked.write_checksum)
                or (subject, intent) != (checked.approved.subject, checked.intent)
            ):
                raise InvalidMutation(
                    "Publication requires its original registered current authority"
                )
            if (self._preview(operation), operation.first_run_id) != (
                checked.permit.preview,
                checked.approved.binding.run_id,
            ):
                raise InvalidMutation(
                    "Registered preview differs from actual publication authority"
                )
            await self._sends(session, request, operation, intent, checked.write_checksum)
            return checked.permit

    async def dispatch(
        self,
        request: TaskAgentStepRequest,
        subject: AuthorizationSubject,
        intent: DocumentPublicationIntent,
        permit: PublicationPermit,
        phase: PublicationPhase,
    ) -> TaskPublicationSendDocument:
        if phase == "preview":
            raise InvalidMutation("Approved publication cannot dispatch a new preview")
        async with self.sessions() as session, session.begin():
            await self._lock(session, request)
            checked = await self.checks.current(session, request, permit.phase)
            operation, tool = await self._rows(session, request)
            if (
                operation is None
                or tool is None
                or self._original(operation, tool, request)
                != (checked.intent, checked.write_checksum)
                or (subject, intent, permit)
                != (checked.approved.subject, checked.intent, checked.permit)
            ):
                raise InvalidMutation("Publication dispatch source or permissions changed")
            if (self._preview(operation), operation.first_run_id) != (
                checked.permit.preview,
                checked.approved.binding.run_id,
            ):
                raise InvalidMutation(
                    "Registered preview differs from actual publication authority"
                )
            rows = await self._sends(session, request, operation, intent, checked.write_checksum)
            native = await self.checks.native.native_attempt(checked.approved.binding, request)
            if any(r is not None and r.status == 200 for _, _, r in rows):
                raise InvalidMutation(
                    "Publication already has a physical receipt; read it without HTTP"
                )
            if any(s.phase == phase and s.native == native for _, s, _ in rows):
                raise IdempotencyConflict(
                    "Publication native attempt already used this physical request"
                )
            if phase == "write":
                if (
                    permit.phase != "write"
                    or any(s.phase == "write" for _, s, _ in rows)
                    or not rows
                ):
                    raise InvalidMutation(
                        "Publication write requires its original verified absence lookup"
                    )
                _, lookup, observed = rows[-1]
                if (
                    lookup.phase != "lookup"
                    or lookup.native != native
                    or observed is None
                    or observed.status != 404
                ):
                    raise InvalidMutation(
                        "Publication write has no actual current absence response"
                    )
            c = request.decision.inputs.context
            if (
                await used_tool_operations(session, c.scope.tenant_id, c.owner_id) >= 4
                or len(rows) >= 4
            ):
                raise InvalidMutation("Task Tool operation budget is exhausted")
            ref = request.approval
            assert ref is not None
            sent = TaskPublicationSendDocument(
                registration_operation_id=capability_operation_id(request),
                publication_operation_id=intent.operation_id,
                sequence=len(rows) + 1,
                phase=phase,
                request_checksum=capability_request_hash(request),
                intent_checksum=intent.checksum,
                native=native,
                actor_principal_id=c.actor_principal_id,
                approval_id=ref.approval_id,
                approval_subject_digest=ref.subject_digest,
                preparation_checksum=ref.preparation_checksum,
                authorized_at=datetime.now(UTC),
            )
            if sent.authorized_at >= min(request.execution_deadline, intent.expires_at):
                raise InvalidMutation("Publication validity expired before physical authorization")
            if (
                await session.get(ActivityOperation, (c.scope.tenant_id, sent.operation_id))
                is not None
            ):
                raise IdempotencyConflict("Publication send identity already exists")
            session.add(
                ActivityOperation(
                    tenant_id=c.scope.tenant_id,
                    operation_id=sent.operation_id,
                    task_id=c.owner_id,
                    operation_type=PUBLICATION_SEND_OPERATION,
                    target_type="publication",
                    target_id=intent.operation_id,
                    request_hash=publication_checksum(sent),
                    state="claimed",
                    attempt_count=1,
                    first_run_id=native.binding.run_id,
                    external_receipt={"dispatch": sent.model_dump(mode="json")},
                )
            )
            operation.attempt_count = sent.sequence
            operation.state = "outcome_unknown"
            await self._audit(
                session,
                request,
                permit,
                "send_authorized",
                sent.operation_id,
                {"send_id": str(sent.operation_id), "phase": phase},
            )
            if await self.checks.native.native_attempt(checked.approved.binding, request) != native:
                raise InvalidMutation(
                    "Publication native attempt changed before send authorization"
                )
        return sent

    async def observe(
        self,
        request: TaskAgentStepRequest,
        subject: AuthorizationSubject,
        intent: DocumentPublicationIntent,
        permit: PublicationPermit,
        sent: TaskPublicationSendDocument,
        phase: Literal["lookup", "write"],
        status: int,
        raw: bytes,
        observed_at: datetime,
    ) -> None:
        if type(status) is not int or status not in (200, 404):
            raise InvalidMutation("Publication observation has no admitted HTTP status")
        response = TaskPublicationResponseDocument(
            send_checksum=publication_checksum(sent),
            status=200 if status == 200 else 404,
            raw_base64=base64.b64encode(raw).decode(),
            observed_at=observed_at,
        )
        if (
            sent.phase != phase
            or sent.actor_principal_id != subject.principal_id
            or (
                subject.tenant_id,
                permit.context.tenant_id,
                permit.context.principal_id,
                permit.intent_checksum,
            )
            != (intent.scope.tenant_id, subject.tenant_id, subject.principal_id, intent.checksum)
            or observed_at > datetime.now(UTC) + timedelta(seconds=1)
        ):
            raise InvalidMutation("Publication observation differs from its original sender")
        # Late receipts are retained without impersonating an active/cancelled SDK
        # attempt. Returning/applying a result will need current authority separately.
        async with self.sessions() as session, session.begin():
            await self._lock(session, request)
            operation, tool = await self._rows(session, request)
            if operation is None or tool is None:
                raise InvalidMutation("Publication observation has no original registration")
            saved_intent, checksum = self._original(operation, tool, request)
            if intent != saved_intent:
                raise InvalidMutation("Publication observation cannot replace its original intent")
            rows = await self._sends(session, request, operation, intent, checksum)
            current = next(((row, s, old) for row, s, old in rows if s == sent), None)
            if current is None:
                raise InvalidMutation("Publication observation has no actual original send")
            row, _, previous = current
            if previous is not None:
                if previous != response:
                    raise IdempotencyConflict("Publication physical response cannot be replaced")
                return
            self._response(intent, checksum, self._preview(operation), sent, response, rows)
            if response.observed_at < sent.authorized_at:
                raise InvalidMutation("Publication observation precedes its actual authorization")
            row.external_receipt = {
                "dispatch": sent.model_dump(mode="json"),
                "response": response.model_dump(mode="json"),
            }
            row.state, row.result_digest = "applied", publication_checksum(response)
            row.completed_run_id, row.outcome_verified_at = (
                sent.native.binding.run_id,
                datetime.now(UTC),
            )
            await self._audit(
                session,
                request,
                permit,
                "response_captured",
                sent.operation_id,
                {"send_id": str(sent.operation_id), "phase": phase, "status": status},
            )

    async def captured(self, request: TaskAgentStepRequest) -> PublicationObservation | None:
        async with self.sessions() as session:
            checked = await self.checks.current(session, request, "write")
            operation, tool = await self._rows(session, request)
            if (
                operation is None
                or tool is None
                or self._original(operation, tool, request)
                != (checked.intent, checked.write_checksum)
            ):
                raise InvalidMutation("Publication result has no exact original registration")
            if (self._preview(operation), operation.first_run_id) != (
                checked.permit.preview,
                checked.approved.binding.run_id,
            ):
                raise InvalidMutation(
                    "Registered preview differs from actual publication authority"
                )
            rows = await self._sends(
                session, request, operation, checked.intent, checked.write_checksum
            )
            for _, sent, response in rows:
                if response is not None and response.status == 200:
                    value = self._response(
                        checked.intent,
                        checked.write_checksum,
                        self._preview(operation),
                        sent,
                        response,
                        rows,
                    )
                    assert isinstance(value, DocumentPublicationReceipt)
                    return PublicationObservation(
                        checked.intent, value, response.raw_response, response.observed_at
                    )
        return None


@dataclass(slots=True)
class BoundPublicationWriteAuthority:
    store: SqlTaskPublicationDispatches
    request: TaskAgentStepRequest
    _sends: dict[str, TaskPublicationSendDocument] = field(default_factory=dict, repr=False)

    async def require(
        self,
        subject: AuthorizationSubject,
        intent: DocumentPublicationIntent,
        phase: PublicationPhase,
    ) -> PublicationPermit:
        return await self.store.require(self.request, subject, intent, phase)

    async def dispatch(
        self,
        subject: AuthorizationSubject,
        intent: DocumentPublicationIntent,
        permit: PublicationPermit,
        request_phase: PublicationPhase,
    ) -> None:
        if request_phase in self._sends:
            raise IdempotencyConflict("Bound publication request already has its physical send")
        sent = await self.store.dispatch(self.request, subject, intent, permit, request_phase)
        self._sends[request_phase] = sent

    async def observe(
        self,
        subject: AuthorizationSubject,
        intent: DocumentPublicationIntent,
        permit: PublicationPermit,
        phase: Literal["lookup", "write"],
        status: int,
        raw_response: bytes,
        observed_at: datetime,
    ) -> None:
        sent = self._sends.get(phase)
        if sent is None:
            raise InvalidMutation("Publication response has no bound physical send")
        await self.store.observe(
            self.request, subject, intent, permit, sent, phase, status, raw_response, observed_at
        )
