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
from gridcrew_application.authorization_capture import capture_authorizations
from gridcrew_application.capability_identity import (
    capability_operation_id,
    capability_request_hash,
)
from gridcrew_application.document_publications import (
    PublicationObservation,
    PublicationPermit,
    PublicationPhase,
)
from gridcrew_contracts.document_publications import (
    DocumentPublicationIntent,
    DocumentPublicationReceipt,
    publication_checksum,
)
from gridcrew_contracts.publication_authorizations import PublicationAuthorizationEnvelope
from gridcrew_contracts.task_agent import TaskAgentStepRequest
from gridcrew_contracts.task_publication_dispatches import (
    PUBLICATION_OPERATION,
    PUBLICATION_SEND_OPERATION,
    TaskPublicationResponseDocument,
    TaskPublicationSendDocument,
)
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.capability_models import ToolCall
from gridcrew_persistence.change_log import append_change
from gridcrew_persistence.models import ActivityOperation
from gridcrew_persistence.publication_authorizations import (
    SqlPublicationSendAuthorizations,
    publication_authorization_capture_envelope,
)
from gridcrew_persistence.publication_facts import PublicationFacts
from gridcrew_persistence.publication_write_checks import (
    CheckedPublicationWrite,
    SqlPublicationWriteChecks,
)
from gridcrew_persistence.tool_operation_budget import used_tool_operations


class SqlTaskPublicationDispatches(PublicationFacts):
    def __init__(
        self,
        checks: SqlPublicationWriteChecks,
        *,
        authorizations: SqlPublicationSendAuthorizations | None = None,
    ) -> None:
        self.checks, self.sessions = checks, checks.sessions
        self.authorizations = authorizations

    async def _lock(self, session: AsyncSession, request: TaskAgentStepRequest) -> None:
        c = request.decision.inputs.context
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
            {"key": f"capability-attempt-task:{c.scope.tenant_id}:{c.owner_id}"},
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

    async def _admit_dispatch(
        self,
        session: AsyncSession,
        request: TaskAgentStepRequest,
        subject: AuthorizationSubject,
        intent: DocumentPublicationIntent,
        permit: PublicationPermit,
        phase: PublicationPhase,
    ) -> tuple[CheckedPublicationWrite, ActivityOperation, TaskPublicationSendDocument]:
        if phase == "preview":
            raise InvalidMutation("Approved publication cannot send a preview")
        checked = await self.checks.current(session, request, permit.phase)
        operation, tool = await self._rows(session, request)
        if (
            operation is None
            or tool is None
            or self._original(operation, tool, request) != (checked.intent, checked.write_checksum)
            or (subject, intent, permit)
            != (checked.approved.subject, checked.intent, checked.permit)
        ):
            raise InvalidMutation("Publication dispatch source or permissions changed")
        if (self._preview(operation), operation.first_run_id) != (
            checked.permit.preview,
            checked.approved.binding.run_id,
        ):
            raise InvalidMutation("Registered preview differs from actual publication authority")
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
            if permit.phase != "write" or any(s.phase == "write" for _, s, _ in rows) or not rows:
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
                raise InvalidMutation("Publication write has no actual current absence response")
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
            send_authorization_protocol="gridcrew.publication.send.v1",
        )
        if sent.authorized_at >= min(request.execution_deadline, intent.expires_at):
            raise InvalidMutation("Publication validity expired before physical authorization")
        if await session.get(ActivityOperation, (c.scope.tenant_id, sent.operation_id)) is not None:
            raise IdempotencyConflict("Publication send identity already exists")
        return checked, operation, sent

    async def dispatch(
        self,
        request: TaskAgentStepRequest,
        subject: AuthorizationSubject,
        intent: DocumentPublicationIntent,
        permit: PublicationPermit,
        phase: PublicationPhase,
    ) -> TaskPublicationSendDocument:
        if phase == "preview" or self.authorizations is None:
            raise InvalidMutation(
                "Publication dispatch requires its controlled authorization producer"
            )
        writer = self.authorizations

        async def sources(session: AsyncSession) -> dict[str, object]:
            operation, tool = await self._rows(session, request)
            if operation is None or tool is None:
                raise InvalidMutation("Publication authorization has no registered request")
            _, checksum = self._original(operation, tool, request)
            return await writer.sources(
                session,
                request,
                subject,
                intent,
                permit,
                self.checks.resources,
                previews=self.checks.previews,
                write_checksum=checksum,
            )

        with capture_authorizations(max_checks=4096) as initial:
            async with self.sessions() as session:
                original_sources = await sources(session)
                _, _, original = await self._admit_dispatch(
                    session, request, subject, intent, permit, phase
                )
        envelope = PublicationAuthorizationEnvelope.model_validate(
            {"iam": publication_authorization_capture_envelope(initial), **original_sources}
        )
        prepared = await writer.prepare(request, original, envelope)
        async with self.sessions() as session, session.begin():
            await self._lock(session, request)
            with capture_authorizations(max_checks=4096) as final:
                latest_sources = await sources(session)
                checked, operation, sent = await self._admit_dispatch(
                    session, request, subject, intent, permit, phase
                )
            if (sent.operation_id, sent.native) != (
                original.operation_id,
                original.native,
            ) or PublicationAuthorizationEnvelope.model_validate(
                {"iam": publication_authorization_capture_envelope(final), **latest_sources}
            ) != envelope:
                raise InvalidMutation(
                    "Publication authority or sources changed during private storage"
                )
            await writer.commit(session, request, sent, prepared)
            c, native = request.decision.inputs.context, sent.native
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
