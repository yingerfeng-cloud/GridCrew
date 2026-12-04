"""Private original IAM for one accepted human decision in the existing transaction."""

import asyncio
import hashlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal, cast

from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSubject,
    IdempotencyConflict,
    InvalidMutation,
    MutationMetadata,
    ResourceAttributes,
    ResourceScope,
)
from gridcrew_contracts import ApprovalCommandMessage
from gridcrew_contracts.approval_authorizations import (
    APPROVAL_AUTHORIZATION_KIND,
    ApprovalDecisionAuthorizationBinding,
    ApprovalDecisionAuthorizationDocument,
    ApprovalDecisionAuthorizationEnvelope,
    ApprovalDecisionSources,
    CapturedApprovalCommand,
    approval_authorization_bytes,
    approval_authorization_checksum,
    approval_authorization_identity,
    approval_authorization_key,
)
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.task_agent_inputs import TaskAgentInputManifest
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.change_log import append_change
from gridcrew_persistence.model_observation_documents import ModelSourceBlobs
from gridcrew_persistence.model_observations import ObservationBlobs
from gridcrew_persistence.models import (
    Approval,
    ApprovalRound,
    Evidence,
    Principal,
    Task,
    TaskCommand,
)
from gridcrew_persistence.selected_permissions import require_current_actions

KIND = APPROVAL_AUTHORIZATION_KIND
SOURCE = "gridcrew.human-approval.temporal-decision.authorization.v1"
SERVICE_VERSION = "gridcrew.human-approval.temporal-decision.v1"


def captured_approval_command(command: TaskCommand) -> CapturedApprovalCommand:
    return CapturedApprovalCommand.model_validate(command, from_attributes=True)


async def approval_decision_sources(
    session: AsyncSession,
    message: ApprovalCommandMessage,
    *,
    workflow_id: str,
    run_id: str,
    expected_status: str,
) -> tuple[CapturedApprovalCommand, ApprovalDecisionSources]:
    """Refresh real SQL sources; identity-map values cannot stand in for a reread."""
    command = await session.scalar(
        select(TaskCommand)
        .where(
            TaskCommand.tenant_id == message.tenant_id,
            TaskCommand.command_id == message.command_id,
        )
        .execution_options(populate_existing=True)
    )
    task = await session.scalar(
        select(Task)
        .where(
            Task.tenant_id == message.tenant_id,
            Task.id == message.task_id,
        )
        .execution_options(populate_existing=True)
    )
    approval = await session.scalar(
        select(Approval)
        .where(
            Approval.tenant_id == message.tenant_id,
            Approval.id == message.approval_id,
        )
        .execution_options(populate_existing=True)
    )
    round_record = await session.scalar(
        select(ApprovalRound)
        .where(
            ApprovalRound.tenant_id == message.tenant_id,
            ApprovalRound.approval_id == message.approval_id,
            ApprovalRound.round == message.round,
        )
        .execution_options(populate_existing=True)
    )
    if command is None or task is None or approval is None or round_record is None:
        raise InvalidMutation("Original approval decision sources are unavailable")
    principal = await session.scalar(
        select(Principal)
        .where(
            Principal.id == command.actor_id,
        )
        .execution_options(populate_existing=True)
    )
    if (
        principal is None
        or (principal.actor_type, principal.status) != ("human", "active")
        or approval.approval_type not in {"deliver_result", "agent_plan"}
        or (
            command.task_id,
            approval.task_id,
            command.target_approval_round,
            command.organization_id,
            command.workspace_id,
            command.actor_id,
            round_record.child_workflow_id,
            round_record.child_run_id,
            command.payload.get("approval_id"),
            command.payload.get("subject_digest"),
        )
        != (
            task.id,
            task.id,
            message.round,
            task.organization_id,
            task.workspace_id,
            round_record.approver_principal_id,
            workflow_id,
            run_id,
            str(approval.id),
            round_record.subject_digest,
        )
        or command.actor_id == task.requester_principal_id
        or round_record.status_view != expected_status
        or datetime.now(UTC) >= min(round_record.deadline_at, command.expires_at)
    ):
        raise InvalidMutation("Original approval decision sources changed or expired")
    executor = None
    if approval.approval_type == "agent_plan":
        manifest = TaskAgentInputManifest.model_validate(task.input_manifest)
        executor = manifest.execution_principal_id
    return captured_approval_command(command), ApprovalDecisionSources(
        tenant_id=task.tenant_id,
        task_id=task.id,
        organization_id=task.organization_id,
        workspace_id=task.workspace_id,
        task_owner_principal_id=task.owner_principal_id,
        requester_principal_id=task.requester_principal_id,
        execution_principal_id=executor,
        employee_release_id=task.employee_release_id,
        task_input_digest=task.input_digest,
        task_input_manifest_checksum=payload_checksum(task.input_manifest),
        task_version=task.version,
        task_risk_level=task.risk_level,
        approval_id=approval.id,
        approval_type=cast(Literal["deliver_result", "agent_plan"], approval.approval_type),
        round=round_record.round,
        target_action=round_record.target_action,
        subject_digest=round_record.subject_digest,
        input_revision_id=round_record.input_revision_id,
        artifact_id=round_record.artifact_id,
        artifact_version=round_record.artifact_version,
        risk_level=round_record.risk_level,
        approver_principal_id=round_record.approver_principal_id,
        escalation_principal_id=round_record.escalation_principal_id,
        deadline_at=round_record.deadline_at,
        child_workflow_id=round_record.child_workflow_id,
        child_run_id=round_record.child_run_id,
        principal_actor_type="human",
        principal_status="active",
    )


async def read_approval_authorization_bytes(
    blobs: ModelSourceBlobs,
    key: str,
    checksum: str,
    size: int,
    *,
    before_get: Callable[[], Awaitable[None]] | None = None,
) -> bytes:
    if type(size) is not int or not 1 <= size <= 262144:
        raise InvalidMutation("Original approval authorization exceeds its byte bound")
    metadata = await asyncio.to_thread(blobs.head, key)
    if (metadata.size_bytes, metadata.checksum, metadata.media_type) != (
        size,
        checksum,
        "application/octet-stream",
    ):
        raise InvalidMutation("Stored approval authorization metadata differs")
    if before_get is not None:
        await before_get()
    raw = await asyncio.to_thread(blobs.get_bytes_bounded, key, 262144)
    if len(raw) != size or hashlib.sha256(raw).hexdigest() != checksum:
        raise InvalidMutation("Stored approval authorization bytes differ")
    return raw


@dataclass(frozen=True, slots=True)
class PreparedApprovalDecisionAuthorization:
    envelope: ApprovalDecisionAuthorizationEnvelope
    document: ApprovalDecisionAuthorizationDocument


class SqlApprovalDecisionAuthorizations:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        authorization: AuthorizationService,
        collector: AuthorizationSubject,
        blobs: ObservationBlobs,
        *,
        environment: str,
    ) -> None:
        if environment not in {"local", "test", "development", "staging", "production"}:
            raise ValueError("Explicit approval authorization storage environment is required")
        if (
            collector.actor_type is not ActorType.SERVICE
            or collector.authentication_method is not AuthenticationMethod.TRUSTED_SYSTEM
        ):
            raise ValueError("Approval authorization requires an independent trusted collector")
        self.sessions, self.authorization, self.collector = sessions, authorization, collector
        self.blobs, self.environment = blobs, environment

    async def require_unused(
        self, session: AsyncSession, envelope: ApprovalDecisionAuthorizationEnvelope
    ) -> None:
        if (
            await session.get(
                Evidence, approval_authorization_identity(envelope.command.command_id)
            )
            is not None
        ):
            raise IdempotencyConflict("Original approval authorization already exists")

    async def collector_context(
        self,
        session: AsyncSession,
        envelope: ApprovalDecisionAuthorizationEnvelope,
    ) -> ActorContext:
        source, subject = envelope.sources, self.collector
        task = await session.scalar(
            select(Task)
            .where(
                Task.tenant_id == source.tenant_id,
                Task.id == source.task_id,
            )
            .execution_options(populate_existing=True)
        )
        if (
            task is None
            or subject.tenant_id != source.tenant_id
            or subject.principal_id in {envelope.command.actor_id, source.execution_principal_id}
            or (
                task.organization_id,
                task.workspace_id,
                task.owner_principal_id,
                task.requester_principal_id,
                task.employee_release_id,
            )
            != (
                source.organization_id,
                source.workspace_id,
                source.task_owner_principal_id,
                source.requester_principal_id,
                source.employee_release_id,
            )
        ):
            raise AuthorizationDenied("Approval collector requires the original scoped Task")
        scope = ResourceScope(task.tenant_id, task.organization_id, task.workspace_id)
        actor = await require_current_actions(
            self.authorization,
            subject,
            (
                (
                    AuthorizationRequest("execution:read", "workflow_execution", task.id, scope),
                    ResourceAttributes(task.owner_principal_id),
                ),
                (
                    AuthorizationRequest("approval:read", "approval", source.approval_id, scope),
                    ResourceAttributes(task.owner_principal_id),
                ),
                (
                    AuthorizationRequest("evidence:create", "evidence", None, scope),
                    ResourceAttributes(subject.principal_id),
                ),
                (
                    AuthorizationRequest(
                        "evidence:read",
                        "evidence",
                        approval_authorization_identity(envelope.command.command_id),
                        scope,
                    ),
                    ResourceAttributes(status="active"),
                ),
            ),
        )

        if (actor.tenant_id, actor.principal_id, actor.actor_type, actor.authentication_method) != (
            subject.tenant_id,
            subject.principal_id,
            subject.actor_type,
            subject.authentication_method,
        ):
            raise AuthorizationDenied("Approval collector identity differs")
        return actor

    async def prepare(
        self, envelope: ApprovalDecisionAuthorizationEnvelope
    ) -> PreparedApprovalDecisionAuthorization:
        from gridcrew_application.historical_approval_authorization import (
            original_approval_decision_authorization_violations,
        )

        async with self.sessions() as session:
            await self.require_unused(session, envelope)
            await self.collector_context(session, envelope)
        if (
            original_approval_decision_authorization_violations(
                envelope,
                message=envelope.message,
                command_checksum=approval_authorization_checksum(envelope.command),
                outcome_checksum=approval_authorization_checksum(envelope.outcome),
                source_checksum=approval_authorization_checksum(envelope.sources),
            )
            != ()
        ):
            raise InvalidMutation("Human decision requires complete allowed original IAM")
        raw = approval_authorization_bytes(envelope)
        ApprovalDecisionAuthorizationEnvelope.model_validate(
            decode_json(raw, max_bytes=262144, max_depth=32, max_nodes=32768)
        )
        source, command, outcome = envelope.sources, envelope.command, envelope.outcome
        document = ApprovalDecisionAuthorizationDocument.model_validate(
            dict(
                tenant_id=source.tenant_id,
                organization_id=source.organization_id,
                workspace_id=source.workspace_id,
                task_id=source.task_id,
                approval_id=source.approval_id,
                round=source.round,
                command_id=command.command_id,
                decision_id=envelope.decision_id,
                actor_principal_id=command.actor_id,
                decision=outcome.decision,
                subject_digest=source.subject_digest,
                command_checksum=approval_authorization_checksum(command),
                outcome_checksum=approval_authorization_checksum(outcome),
                source_checksum=approval_authorization_checksum(source),
                workflow_id=source.child_workflow_id,
                run_id=source.child_run_id,
                confirmed_at=outcome.decided_at,
                evaluator_checksum=envelope.initial.evaluator_checksum,
                check_count=len(envelope.initial.checks) + len(envelope.final.checks),
                object_key="pending",
                body_checksum=hashlib.sha256(raw).hexdigest(),
                body_bytes=len(raw),
            )
        )
        document = document.model_copy(
            update={"object_key": approval_authorization_key(self.environment, document)}
        )
        await asyncio.to_thread(
            self.blobs.put_bytes,
            document.object_key,
            raw,
            media_type="application/octet-stream",
            checksum=document.body_checksum,
        )

        async def current() -> None:
            async with self.sessions() as session:
                await self.collector_context(session, envelope)

        await read_approval_authorization_bytes(
            self.blobs,
            document.object_key,
            document.body_checksum,
            document.body_bytes,
            before_get=current,
        )
        await current()
        return PreparedApprovalDecisionAuthorization(envelope, document)

    async def commit(
        self,
        session: AsyncSession,
        prepared: PreparedApprovalDecisionAuthorization,
    ) -> ApprovalDecisionAuthorizationBinding:
        envelope = prepared.envelope
        await self.require_unused(session, envelope)
        command, source = await approval_decision_sources(
            session,
            envelope.message,
            workflow_id=envelope.sources.child_workflow_id,
            run_id=envelope.sources.child_run_id,
            expected_status="pending",
        )
        if command != envelope.command or source != envelope.sources:
            raise InvalidMutation("Approval sources changed before atomic evidence commit")
        actor = await self.collector_context(session, envelope)
        document = prepared.document
        identity = approval_authorization_identity(document.command_id)
        digest = approval_authorization_checksum(document)
        session.add(
            Evidence(
                id=identity,
                tenant_id=document.tenant_id,
                organization_id=document.organization_id,
                workspace_id=document.workspace_id,
                source_kind=KIND,
                source=SOURCE,
                request_id=str(identity),
                service_or_model_version=SERVICE_VERSION,
                data_time=document.confirmed_at,
                checksum=digest,
                verification_status="verified",
                verification_details=document.model_dump(mode="json"),
                schema_version=1,
                actor_id=actor.principal_id,
                correlation_id=actor.correlation_id,
                trace_id=actor.trace_id,
            )
        )
        await append_change(
            session,
            context=actor,
            metadata=MutationMetadata(
                action="approval:decision_authorization_captured",
                idempotency_key=f"approval-authorization:{identity}",
                request_digest=digest,
                policy_versions=actor.policy_versions,
            ),
            object_type="evidence",
            object_id=identity,
            object_version=1,
            before=None,
            organization_id=document.organization_id,
            workspace_id=document.workspace_id,
            result={"id": str(identity), "command_id": str(document.command_id)},
        )
        return ApprovalDecisionAuthorizationBinding(evidence_id=identity, evidence_checksum=digest)
