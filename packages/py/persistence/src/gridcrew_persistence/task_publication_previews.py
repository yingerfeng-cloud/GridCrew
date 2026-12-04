"""Immutable preview Tool registration and fenced dispatch facts on the original Task."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid5

from gridcrew_application import (
    AuthorizationSubject,
    IdempotencyConflict,
    InvalidMutation,
    MutationMetadata,
)
from gridcrew_application.authorization_capture import capture_authorizations
from gridcrew_application.document_publications import PublicationPermit, PublicationPhase
from gridcrew_contracts.document_publications import DocumentPublicationIntent
from gridcrew_contracts.publication_authorizations import PublicationAuthorizationEnvelope
from gridcrew_contracts.task_publication_previews import (
    PREVIEW_OPERATION,
    TaskPublicationPreviewDispatch,
    TaskPublicationPreviewRequest,
)
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.capability_models import ToolCall
from gridcrew_persistence.change_log import append_change
from gridcrew_persistence.models import ActivityOperation
from gridcrew_persistence.publication_authorizations import (
    SqlPublicationSendAuthorizations,
    publication_authorization_capture_envelope,
)
from gridcrew_persistence.publication_preview_checks import (
    CheckedPublicationPreview,
    SqlPublicationPreviewChecks,
)
from gridcrew_persistence.tool_operation_budget import used_tool_operations


class SqlTaskPublicationPreviews:
    def __init__(
        self,
        checks: SqlPublicationPreviewChecks,
        *,
        authorizations: SqlPublicationSendAuthorizations | None = None,
    ) -> None:
        self.checks, self.sessions = checks, checks.sessions
        self.authorizations = authorizations

    async def _lock(self, session: AsyncSession, request: TaskPublicationPreviewRequest) -> None:
        c = request.opening.decision.inputs.context
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
            {"key": f"capability-attempt-task:{c.scope.tenant_id}:{c.owner_id}"},
        )

    async def _rows(
        self, session: AsyncSession, request: TaskPublicationPreviewRequest
    ) -> tuple[ActivityOperation | None, ToolCall | None]:
        c = request.opening.decision.inputs.context
        return (
            await session.get(ActivityOperation, (c.scope.tenant_id, request.operation_id)),
            await session.scalar(
                select(ToolCall).where(
                    ToolCall.tenant_id == c.scope.tenant_id,
                    ToolCall.operation_id == request.operation_id,
                )
            ),
        )

    @staticmethod
    def _original(
        operation: ActivityOperation, tool: ToolCall, request: TaskPublicationPreviewRequest
    ) -> None:
        c, ref = request.opening.decision.inputs.context, request.requirement.capability
        candidate = request.opening.decision.cognition.decision
        assert candidate is not None
        if (
            operation.tenant_id,
            operation.operation_id,
            operation.task_id,
            operation.operation_type,
            operation.target_type,
            operation.target_id,
            operation.request_hash,
        ) != (
            c.scope.tenant_id,
            request.operation_id,
            c.owner_id,
            PREVIEW_OPERATION,
            "tool",
            ref.object_id,
            request.checksum,
        ) or (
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
        ) != (
            uuid5(request.operation_id, "registration"),
            c.scope.tenant_id,
            c.owner_id,
            c.release.object_id,
            c.scope.organization_id,
            c.scope.workspace_id,
            request.operation_id,
            candidate.evidence_id,
            ref.object_id,
            ref.version,
            request.checksum,
            request.model_dump(mode="json"),
            c.actor_principal_id,
            None,
            None,
            None,
        ):
            raise IdempotencyConflict("Preview registration differs from its original Task intent")

    async def prepare(self, request: TaskPublicationPreviewRequest) -> CheckedPublicationPreview:
        request = TaskPublicationPreviewRequest.model_validate(request.model_dump())
        async with self.sessions() as session:
            await self.checks.current(session, request)
        c, ref = request.opening.decision.inputs.context, request.requirement.capability
        candidate = request.opening.decision.cognition.decision
        assert candidate is not None
        async with self.sessions() as session, session.begin():
            await self._lock(session, request)
            checked = await self.checks.current(session, request)
            operation, tool = await self._rows(session, request)
            if operation is not None or tool is not None:
                if operation is None or tool is None:
                    raise IdempotencyConflict("Preview has incomplete original registration")
                self._original(operation, tool, request)
                return checked
            session.add(
                ActivityOperation(
                    tenant_id=c.scope.tenant_id,
                    operation_id=request.operation_id,
                    task_id=c.owner_id,
                    operation_type=PREVIEW_OPERATION,
                    target_type="tool",
                    target_id=ref.object_id,
                    request_hash=request.checksum,
                    state="claimed",
                    first_run_id=checked.binding.run_id,
                    attempt_count=0,
                )
            )
            await session.flush()
            identity = uuid5(request.operation_id, "registration")
            session.add(
                ToolCall(
                    id=identity,
                    tenant_id=c.scope.tenant_id,
                    task_id=c.owner_id,
                    release_id=c.release.object_id,
                    organization_id=c.scope.organization_id,
                    workspace_id=c.scope.workspace_id,
                    operation_id=request.operation_id,
                    decision_evidence_id=candidate.evidence_id,
                    capability_id=ref.object_id,
                    capability_version=ref.version,
                    request_hash=request.checksum,
                    snapshot=request.model_dump(mode="json"),
                    created_by=c.actor_principal_id,
                    created_at=datetime.now(UTC),
                    parent_skill_run_id=None,
                    tool_slot=None,
                    native_request_hash=None,
                )
            )
            await append_change(
                session,
                context=checked.permit.context,
                metadata=MutationMetadata(
                    action="tool_call:preview_registered",
                    idempotency_key=f"publication-preview:{request.operation_id}:register",
                    request_digest=request.checksum,
                    policy_versions=checked.permit.context.policy_versions,
                ),
                object_type="tool_call",
                object_id=identity,
                object_version=1,
                result={
                    "id": str(identity),
                    "operation_id": str(request.operation_id),
                    "request_hash": request.checksum,
                },
                before=None,
                organization_id=c.scope.organization_id,
                workspace_id=c.scope.workspace_id,
            )
        return checked

    async def require(
        self,
        request: TaskPublicationPreviewRequest,
        subject: AuthorizationSubject,
        intent: DocumentPublicationIntent,
        phase: PublicationPhase,
    ) -> PublicationPermit:
        if phase != "preview":
            raise InvalidMutation("Preview authority cannot authorize publication lookup or write")
        async with self.sessions() as session:
            checked = await self.checks.current(session, request)
            operation, tool = await self._rows(session, request)
            if operation is None or tool is None:
                raise InvalidMutation("Preview has no original registered intent")
            self._original(operation, tool, request)
            if subject != checked.subject or intent != checked.intent:
                raise IdempotencyConflict("Preview current source differs from its prepared intent")
            if operation.attempt_count > 0 and not (operation.external_receipt or {}).get(
                "capture"
            ):
                raise InvalidMutation(
                    "Preview send outcome is unresolved; no duplicate HTTP is authorized"
                )
            return checked.permit

    async def _admit_dispatch(
        self,
        session: AsyncSession,
        request: TaskPublicationPreviewRequest,
        subject: AuthorizationSubject,
        intent: DocumentPublicationIntent,
        permit: PublicationPermit,
    ) -> tuple[
        CheckedPublicationPreview, ActivityOperation, ToolCall, TaskPublicationPreviewDispatch
    ]:
        checked = await self.checks.current(session, request)
        operation, tool = await self._rows(session, request)
        if operation is None or tool is None:
            raise InvalidMutation("Preview dispatch has no registered Tool")
        self._original(operation, tool, request)
        if (subject, intent, permit) != (checked.subject, checked.intent, checked.permit):
            raise IdempotencyConflict("Preview dispatch source or permissions changed")
        if (
            operation.state != "claimed"
            or operation.attempt_count != 0
            or operation.external_receipt is not None
        ):
            raise IdempotencyConflict(
                "Preview already has a send slot or physical result; do not resend"
            )
        c = request.opening.decision.inputs.context
        used = await used_tool_operations(session, c.scope.tenant_id, c.owner_id)
        if used + checked.planned_tool_operations > 4:
            raise InvalidMutation("Task has insufficient remaining Tool operations for this plan")
        native = await self.checks.native.native_attempt(checked.binding, request)
        document = TaskPublicationPreviewDispatch(
            request=request,
            intent=intent,
            native=native,
            dispatched_at=datetime.now(UTC),
            send_authorization_protocol="gridcrew.publication.send.v1",
        )
        return checked, operation, tool, document

    async def dispatch(
        self,
        request: TaskPublicationPreviewRequest,
        subject: AuthorizationSubject,
        intent: DocumentPublicationIntent,
        permit: PublicationPermit,
        phase: PublicationPhase,
    ) -> None:
        if phase != "preview" or self.authorizations is None:
            raise InvalidMutation("Preview dispatch requires its controlled authorization producer")
        writer = self.authorizations
        with capture_authorizations(max_checks=4096) as initial:
            async with self.sessions() as session:
                sources = await writer.sources(
                    session, request, subject, intent, permit, self.checks
                )
                _, _, _, original = await self._admit_dispatch(
                    session, request, subject, intent, permit
                )
        envelope = PublicationAuthorizationEnvelope(
            iam=publication_authorization_capture_envelope(initial), **sources
        )
        prepared = await writer.prepare(request, original, envelope)
        async with self.sessions() as session, session.begin():
            await self._lock(session, request)
            with capture_authorizations(max_checks=4096) as final:
                latest = await writer.sources(
                    session, request, subject, intent, permit, self.checks
                )
                checked, operation, tool, document = await self._admit_dispatch(
                    session, request, subject, intent, permit
                )
            if (
                document.native != original.native
                or PublicationAuthorizationEnvelope(
                    iam=publication_authorization_capture_envelope(final), **latest
                )
                != envelope
            ):
                raise InvalidMutation("Preview authority or sources changed during private storage")
            await writer.commit(session, request, document, prepared)
            c = request.opening.decision.inputs.context
            native = document.native
            operation.attempt_count = 1
            operation.external_receipt = {"dispatch": document.model_dump(mode="json")}
            await append_change(
                session,
                context=permit.context,
                metadata=MutationMetadata(
                    action="tool_call:preview_dispatched",
                    idempotency_key=f"publication-preview:{request.operation_id}:dispatch",
                    request_digest=request.checksum,
                    policy_versions=permit.context.policy_versions,
                ),
                object_type="tool_call",
                object_id=tool.id,
                object_version=1,
                result={
                    "operation_id": str(request.operation_id),
                    "native_checksum": native.request_checksum,
                },
                before=None,
                organization_id=c.scope.organization_id,
                workspace_id=c.scope.workspace_id,
            )
            if await self.checks.native.native_attempt(checked.binding, request) != native:
                raise InvalidMutation("Preview native attempt changed before send authorization")

    async def recorded(
        self, session: AsyncSession, request: TaskPublicationPreviewRequest
    ) -> tuple[ActivityOperation, TaskPublicationPreviewDispatch]:
        operation, tool = await self._rows(session, request)
        if operation is None or tool is None:
            raise InvalidMutation("Preview has no original durable dispatch")
        self._original(operation, tool, request)
        if operation.attempt_count != 1 or operation.external_receipt is None:
            raise InvalidMutation("Preview has no actual send authorization")
        value = TaskPublicationPreviewDispatch.model_validate(
            operation.external_receipt.get("dispatch")
        )
        if value.request != request or operation.first_run_id != value.native.binding.run_id:
            raise InvalidMutation("Preview dispatch does not match its registered native source")
        return operation, value


@dataclass(frozen=True, slots=True)
class BoundPublicationPreviewAuthority:
    store: SqlTaskPublicationPreviews
    request: TaskPublicationPreviewRequest
    capture_preflight: Callable[[TaskPublicationPreviewRequest], Awaitable[None]]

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
        await self.capture_preflight(self.request)
        await self.store.dispatch(self.request, subject, intent, permit, request_phase)

    async def observe(
        self,
        subject: AuthorizationSubject,
        intent: DocumentPublicationIntent,
        permit: PublicationPermit,
        phase: str,
        status: int,
        raw_response: bytes,
        observed_at: datetime,
    ) -> None:
        raise InvalidMutation("Preview authority cannot capture publication lookup or write")
