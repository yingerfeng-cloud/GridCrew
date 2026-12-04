"""Durable, append-only Task input rounds driven by Temporal waits."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Literal, cast
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from gridcrew_application import (
    Action,
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSubject,
    InvalidMutation,
    ResourceAttributes,
    ResourceNotFound,
    ResourceScope,
)
from gridcrew_application.task_commands import REVIEW_CONTEXT_SCHEMA
from gridcrew_application.task_input_values import (
    TaskAgentInputValueValidator,
    TaskInputValueTarget,
)
from gridcrew_contracts import (
    CommandProcessingResult,
    InputCommandMessage,
    InputRevisionOutcome,
    OpenInputRequestInput,
)
from gridcrew_contracts.assembly import AssetScopeContract, PayloadReference
from gridcrew_contracts.task_agent_handoff_values import (
    TaskAgentHandoffInputValues,
)
from gridcrew_contracts.task_agent_input_values import (
    TaskAgentInputRequestSchema,
    TaskAgentInputValues,
)
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from gridcrew_persistence.authorization import SqlAuthorizationReader, SqlSecurityAuditWriter
from gridcrew_persistence.command_lock import lock_command
from gridcrew_persistence.models import (
    Approval,
    ApprovalDecision,
    AuditEvent,
    CommandReceipt,
    InputRequest,
    InputRevision,
    InputRevisionArtifact,
    OutboxEvent,
    Principal,
    Task,
    TaskCommand,
    WorkflowExecutionChain,
    WorkflowExecutionRun,
)
from gridcrew_persistence.task_agent_handoffs import (
    add_handoff_resolution,
    handoff_command_checksum,
    read_handoff_preparation,
)

_INPUT_REQUEST_NAMESPACE = uuid5(NAMESPACE_URL, "gridcrew/m2/input-request/v1")
_INPUT_REVISION_NAMESPACE = uuid5(NAMESPACE_URL, "gridcrew/m2/input-revision/v1")


class SqlInputActivityStore:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        authorization: AuthorizationService,
        *,
        input_values: TaskAgentInputValueValidator | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._authorization = authorization
        self._input_values = input_values

    @classmethod
    def from_engine(
        cls, engine: AsyncEngine, *, input_values: TaskAgentInputValueValidator | None = None
    ) -> SqlInputActivityStore:
        return cls(
            async_sessionmaker(engine, expire_on_commit=False),
            AuthorizationService(
                SqlAuthorizationReader.from_engine(engine),
                SqlSecurityAuditWriter.from_engine(engine),
            ),
            input_values=input_values,
        )

    async def open(
        self,
        request: OpenInputRequestInput,
        *,
        workflow_id: str,
        run_id: str,
    ) -> OpenInputRequestInput:
        async with self._session_factory() as session, session.begin():
            task = await _task(session, request.tenant_id, request.task_id)
            if (
                task.input_manifest.get("require_approval") is not True
                or task.requester_principal_id != request.assignee_principal_id
            ):
                raise ValueError("input assignee is not the Task requester")
            await _require_parent_chain(session, task, workflow_id, run_id)
            latest = await _latest_revision(session, task)
            baseline = latest.input_digest if latest else task.input_digest
            if request.baseline_input_digest != baseline:
                raise ValueError("input round baseline is stale")
            previous_decision = await session.scalar(
                select(ApprovalDecision.decision)
                .join(
                    Approval,
                    (Approval.tenant_id == ApprovalDecision.tenant_id)
                    & (Approval.id == ApprovalDecision.approval_id),
                )
                .where(
                    Approval.tenant_id == request.tenant_id,
                    Approval.task_id == request.task_id,
                )
                .order_by(ApprovalDecision.decided_at.desc())
                .limit(1)
            )
            if previous_decision != "changes_requested":
                raise ValueError("input round was not requested by an approval decision")
            request_id = _request_id(request)
            persisted = await session.scalar(
                select(InputRequest)
                .where(
                    InputRequest.tenant_id == request.tenant_id,
                    InputRequest.task_id == request.task_id,
                    InputRequest.round == request.round,
                )
                .with_for_update()
            )
            if persisted is None:
                session.add(
                    InputRequest(
                        id=request_id,
                        tenant_id=request.tenant_id,
                        task_id=request.task_id,
                        round=request.round,
                        schema=REVIEW_CONTEXT_SCHEMA,
                        baseline_input_digest=request.baseline_input_digest,
                        assignee_principal_id=request.assignee_principal_id,
                        deadline_at=request.deadline_at,
                        close_reason=None,
                        closed_at=None,
                    )
                )
            elif (
                persisted.id != request_id
                or persisted.schema != REVIEW_CONTEXT_SCHEMA
                or persisted.baseline_input_digest != request.baseline_input_digest
                or persisted.assignee_principal_id != request.assignee_principal_id
                or persisted.deadline_at != request.deadline_at
            ):
                raise ValueError("input round differs from its persisted request")
            await session.flush()
        return request

    async def accept(
        self,
        message: InputCommandMessage,
        *,
        workflow_id: str,
        run_id: str,
    ) -> CommandProcessingResult:
        async with self._session_factory() as session:
            initial = await session.scalar(
                select(TaskCommand).where(
                    TaskCommand.tenant_id == message.tenant_id,
                    TaskCommand.command_id == message.command_id,
                )
            )
            if initial is None:
                raise ValueError("input command is not persisted")
            actor_id = initial.actor_id
            organization_id = initial.organization_id
            workspace_id = initial.workspace_id
            correlation_id = initial.correlation_id
            trace_id = initial.trace_id
        snapshot, auth = await self._authorization.authorize_with_snapshot(
            principal_id=actor_id,
            actor_type=ActorType.HUMAN,
            authentication_method=AuthenticationMethod.TRUSTED_SYSTEM,
            tenant_id=message.tenant_id,
            request=AuthorizationRequest(
                action=Action.TASK_PROVIDE_INPUT.value,
                resource_type="task",
                resource_id=message.task_id,
                scope=ResourceScope(
                    message.tenant_id,
                    organization_id=organization_id,
                    workspace_id=workspace_id,
                ),
            ),
            resource=ResourceAttributes(),
            source_fingerprint="internal:input-activity",
            correlation_id=correlation_id,
            trace_id=trace_id,
        )
        async with self._session_factory() as session, session.begin():
            await lock_command(session, message.tenant_id, message.command_id)
            command = await session.scalar(
                select(TaskCommand).where(
                    TaskCommand.tenant_id == message.tenant_id,
                    TaskCommand.command_id == message.command_id,
                )
            )
            if command is None:
                raise ValueError("input command disappeared")
            if (
                command.task_id != message.task_id
                or command.command_type != "provide_input"
                or command.target_input_round != message.round
            ):
                raise ValueError("input command identity or round differs from its durable receipt")
            existing = await _terminal_receipt(session, command)
            if existing is not None:
                return existing
            task = await _task(session, message.tenant_id, message.task_id)
            await _require_parent_chain(session, task, workflow_id, run_id)
            request = await session.scalar(
                select(InputRequest)
                .where(
                    InputRequest.tenant_id == message.tenant_id,
                    InputRequest.task_id == message.task_id,
                    InputRequest.round == message.round,
                )
                .with_for_update()
            )
            if request is None:
                return await _reject(session, command, "input_round_missing", run_id)
            principal = await session.scalar(
                select(Principal)
                .where(Principal.id == command.actor_id, Principal.status == "active")
                .with_for_update()
            )
            if (
                command.command_type != "provide_input"
                or command.task_id != task.id
                or command.target_input_round != message.round
                or command.actor_id != request.assignee_principal_id
                or command.organization_id != task.organization_id
                or command.workspace_id != task.workspace_id
                or request.close_reason is not None
                or request.deadline_at <= datetime.now(UTC)
                or principal is None
                or principal.actor_type != "human"
            ):
                return await _reject(session, command, "input_round_not_claimable", run_id)
            if snapshot is None or not auth.allowed:
                return await _reject(session, command, "authorization_revoked", run_id)
            values = command.payload.get("values")
            artifact_references: tuple[PayloadReference, ...] = ()
            handoff = request.schema.get("profile") == "gridcrew.task.agent.handoff-input.v1"
            if handoff:
                try:
                    if command.expires_at <= datetime.now(UTC):
                        return await _reject(session, command, "input_command_expired", run_id)
                    await read_handoff_preparation(session, task, request)
                    handoff_values = TaskAgentHandoffInputValues.model_validate(values)
                    if command.payload_hash != handoff_command_checksum(command):
                        return await _reject(session, command, "input_command_changed", run_id)
                    if command.payload.get("input_request_checksum") != payload_checksum(
                        request.schema
                    ):
                        return await _reject(session, command, "input_schema_changed", run_id)
                    normalized_values: dict[str, object] = handoff_values.model_dump(mode="json")
                except (InvalidMutation, ResourceNotFound, ValueError):
                    return await _reject(session, command, "input_values_invalid", run_id)
                snapshot, auth = await self._authorization.authorize_with_snapshot(
                    principal_id=actor_id,
                    actor_type=ActorType.HUMAN,
                    authentication_method=AuthenticationMethod.TRUSTED_SYSTEM,
                    tenant_id=message.tenant_id,
                    request=AuthorizationRequest(
                        Action.TASK_PROVIDE_INPUT.value,
                        "task",
                        task.id,
                        ResourceScope(task.tenant_id, task.organization_id, task.workspace_id),
                    ),
                    resource=ResourceAttributes(),
                    source_fingerprint="internal:input-activity",
                    correlation_id=correlation_id,
                    trace_id=trace_id,
                )
                if snapshot is None or not auth.allowed:
                    return await _reject(session, command, "authorization_revoked", run_id)
                await session.refresh(task)
                await session.refresh(principal)
                await _require_parent_chain(session, task, workflow_id, run_id)
                await read_handoff_preparation(session, task, request)
                if (
                    principal.status != "active"
                    or principal.actor_type != "human"
                    or request.deadline_at <= datetime.now(UTC)
                ):
                    return await _reject(session, command, "input_target_changed", run_id)
            elif request.schema == REVIEW_CONTEXT_SCHEMA:
                if not isinstance(values, dict) or set(values) != {"review_context"}:
                    return await _reject(session, command, "input_values_invalid", run_id)
                context = values.get("review_context")
                if (
                    not isinstance(context, str)
                    or not context.strip()
                    or len(context) > 512
                    or "\x00" in context
                ):
                    return await _reject(session, command, "input_values_invalid", run_id)
                normalized_values = {"review_context": context.strip()}
            else:
                if self._input_values is None:
                    return await _reject(session, command, "input_schema_unsupported", run_id)
                try:
                    descriptor = TaskAgentInputRequestSchema.model_validate(request.schema)
                    if command.payload.get("input_request_checksum") != payload_checksum(
                        request.schema
                    ):
                        return await _reject(session, command, "input_schema_changed", run_id)
                    normalized = await self._input_values.validate(
                        AuthorizationSubject(
                            command.actor_id,
                            ActorType.HUMAN,
                            AuthenticationMethod.TRUSTED_SYSTEM,
                            message.tenant_id,
                            "internal:input-activity",
                            correlation_id,
                            trace_id,
                        ),
                        TaskInputValueTarget(
                            AssetScopeContract(
                                tenant_id=task.tenant_id,
                                organization_id=task.organization_id,
                                workspace_id=task.workspace_id,
                            ),
                            task.id,
                            task.employee_release_id,
                            request.baseline_input_digest,
                            request.id,
                        ),
                        descriptor,
                        TaskAgentInputValues.model_validate(values),
                    )
                except AuthorizationDenied:
                    return await _reject(
                        session, command, "input_source_authorization_revoked", run_id
                    )
                except (InvalidMutation, ResourceNotFound, ValueError):
                    return await _reject(session, command, "input_values_invalid", run_id)
                snapshot, auth = await self._authorization.authorize_with_snapshot(
                    principal_id=actor_id,
                    actor_type=ActorType.HUMAN,
                    authentication_method=AuthenticationMethod.TRUSTED_SYSTEM,
                    tenant_id=message.tenant_id,
                    request=AuthorizationRequest(
                        action=Action.TASK_PROVIDE_INPUT.value,
                        resource_type="task",
                        resource_id=message.task_id,
                        scope=ResourceScope(
                            message.tenant_id,
                            organization_id=organization_id,
                            workspace_id=workspace_id,
                        ),
                    ),
                    resource=ResourceAttributes(),
                    source_fingerprint="internal:input-activity",
                    correlation_id=correlation_id,
                    trace_id=trace_id,
                )
                if snapshot is None or not auth.allowed:
                    return await _reject(session, command, "authorization_revoked", run_id)
                await session.refresh(task)
                await _require_parent_chain(session, task, workflow_id, run_id)
                if (
                    (task.organization_id, task.workspace_id)
                    != (command.organization_id, command.workspace_id)
                    or request.deadline_at <= datetime.now(UTC)
                    or task.employee_release_id != descriptor.release.object_id
                ):
                    return await _reject(session, command, "input_target_changed", run_id)
                normalized_values = normalized.values.model_dump(mode="json")
                artifact_references = normalized.artifacts
            latest = await _latest_revision(session, task)
            expected_baseline = latest.input_digest if latest else task.input_digest
            if request.baseline_input_digest != expected_baseline:
                return await _reject(session, command, "input_baseline_changed", run_id)
            revision_number = 1
            revision_id = uuid5(
                _INPUT_REVISION_NAMESPACE,
                f"{message.tenant_id}:{request.id}:{message.command_id}",
            )
            digest_body: dict[str, object] = {
                "schema_version": 1,
                "task_id": str(task.id),
                "round": message.round,
                "revision": revision_number,
                "baseline_input_digest": request.baseline_input_digest,
                "values": normalized_values,
            }
            if request.schema != REVIEW_CONTEXT_SCHEMA:
                digest_body["schema_version"] = 4 if handoff else 2
                digest_body["input_request_checksum"] = payload_checksum(request.schema)
            input_digest = (
                _digest(digest_body)
                if request.schema == REVIEW_CONTEXT_SCHEMA
                else payload_checksum(digest_body)
            )
            revision_row = InputRevision(
                id=revision_id,
                tenant_id=message.tenant_id,
                task_id=task.id,
                request_id=request.id,
                round=message.round,
                revision=revision_number,
                submitted_by=command.actor_id,
                values=normalized_values,
                input_digest=input_digest,
            )
            session.add(revision_row)
            session.add_all(
                InputRevisionArtifact(
                    tenant_id=task.tenant_id,
                    input_revision_id=revision_id,
                    artifact_id=ref.artifact_id,
                    artifact_version=ref.artifact_version,
                )
                for ref in artifact_references
            )
            request.close_reason = "provided"
            request.closed_at = datetime.now(UTC)
            if handoff:
                revision_row.created_at = request.closed_at
            await _append_receipt(session, command, "accepted", None, run_id)
            await _append_receipt(session, command, "completed", "input_revision_added", run_id)
            await _audit_revision(
                session,
                task,
                command,
                revision_id=revision_id,
                round=message.round,
                input_digest=input_digest,
                policy_versions=auth.policy_versions,
            )
            await session.flush()
            outcome = InputRevisionOutcome(
                request_id=request.id,
                revision_id=revision_id,
                round=message.round,
                revision=revision_number,
                input_digest=input_digest,
                submitted_by=command.actor_id,
            )
            if handoff:
                await add_handoff_resolution(session, task, request, command, outcome, run_id)
                await session.flush()
            return CommandProcessingResult(
                command_id=message.command_id,
                phase="completed",
                result_code="input_revision_added",
                result_summary={"round": message.round, "revision_id": str(revision_id)},
                input_revision=outcome,
            )

    async def timeout(
        self,
        request: OpenInputRequestInput,
        *,
        workflow_id: str,
        run_id: str,
    ) -> OpenInputRequestInput:
        async with self._session_factory() as session, session.begin():
            task = await _task(session, request.tenant_id, request.task_id)
            await _require_parent_chain(session, task, workflow_id, run_id)
            persisted = await session.scalar(
                select(InputRequest)
                .where(
                    InputRequest.tenant_id == request.tenant_id,
                    InputRequest.task_id == request.task_id,
                    InputRequest.round == request.round,
                )
                .with_for_update()
            )
            if persisted is None or persisted.id != _request_id(request):
                raise ValueError("input timeout targets another request")
            if persisted.close_reason is None:
                persisted.close_reason = "timed_out"
                persisted.closed_at = datetime.now(UTC)
            elif persisted.close_reason != "timed_out":
                raise ValueError("input revision already won the timeout race")
            await session.flush()
        return request


async def _task(session: AsyncSession, tenant_id: UUID, task_id: UUID) -> Task:
    task = await session.scalar(select(Task).where(Task.tenant_id == tenant_id, Task.id == task_id))
    if task is None:
        raise ValueError("input Task is not present")
    return task


async def _require_parent_chain(
    session: AsyncSession, task: Task, workflow_id: str, run_id: str
) -> None:
    chain = await session.scalar(
        select(WorkflowExecutionChain)
        .where(
            WorkflowExecutionChain.tenant_id == task.tenant_id,
            WorkflowExecutionChain.task_id == task.id,
        )
        .execution_options(populate_existing=True)
    )
    if chain is None or chain.workflow_id != workflow_id or chain.current_run_id != run_id:
        raise ValueError("input Activity is not in the acknowledged parent Task Run")


async def _latest_revision(session: AsyncSession, task: Task) -> InputRevision | None:
    revision: InputRevision | None = await session.scalar(
        select(InputRevision)
        .where(InputRevision.tenant_id == task.tenant_id, InputRevision.task_id == task.id)
        .order_by(InputRevision.round.desc(), InputRevision.revision.desc())
        .limit(1)
    )
    return revision


def _request_id(request: OpenInputRequestInput) -> UUID:
    return uuid5(
        _INPUT_REQUEST_NAMESPACE,
        f"{request.tenant_id}:{request.task_id}:{request.round}",
    )


async def _terminal_receipt(
    session: AsyncSession, command: TaskCommand
) -> CommandProcessingResult | None:
    receipt = await session.scalar(
        select(CommandReceipt)
        .where(
            CommandReceipt.tenant_id == command.tenant_id,
            CommandReceipt.command_id == command.command_id,
            CommandReceipt.phase.in_(("completed", "rejected")),
        )
        .order_by(CommandReceipt.receipt_sequence.desc())
        .limit(1)
    )
    if receipt is None:
        return None
    revision = None
    if receipt.phase == "completed":
        persisted = await session.scalar(
            select(InputRevision).where(
                InputRevision.tenant_id == command.tenant_id,
                InputRevision.task_id == command.task_id,
                InputRevision.submitted_by == command.actor_id,
                InputRevision.round == command.target_input_round,
            )
        )
        if persisted is None:
            raise ValueError("completed input command has no revision")
        revision = InputRevisionOutcome(
            request_id=persisted.request_id,
            revision_id=persisted.id,
            round=persisted.round,
            revision=persisted.revision,
            input_digest=persisted.input_digest,
            submitted_by=persisted.submitted_by,
        )
    return CommandProcessingResult(
        command_id=command.command_id,
        phase=cast(Literal["completed", "rejected"], receipt.phase),
        result_code=receipt.result_code or "unknown",
        result_summary=receipt.result_summary,
        input_revision=revision,
    )


async def _reject(
    session: AsyncSession, command: TaskCommand, code: str, run_id: str
) -> CommandProcessingResult:
    await _append_receipt(session, command, "rejected", code, run_id)
    return CommandProcessingResult(
        command_id=command.command_id,
        phase="rejected",
        result_code=code,
        result_summary={"reason": code},
    )


async def _append_receipt(
    session: AsyncSession,
    command: TaskCommand,
    phase: str,
    result_code: str | None,
    run_id: str,
) -> None:
    current = await session.scalar(
        select(CommandReceipt.receipt_sequence)
        .where(
            CommandReceipt.tenant_id == command.tenant_id,
            CommandReceipt.command_id == command.command_id,
        )
        .order_by(CommandReceipt.receipt_sequence.desc())
        .limit(1)
    )
    sequence = (current or 0) + 1
    generation = await session.scalar(
        select(WorkflowExecutionRun.run_generation).where(
            WorkflowExecutionRun.tenant_id == command.tenant_id,
            WorkflowExecutionRun.task_id == command.task_id,
            WorkflowExecutionRun.run_id == run_id,
        )
    )
    if generation is None:
        raise ValueError("input receipt has no acknowledged Run generation")
    now = datetime.now(UTC)
    session.add(
        CommandReceipt(
            tenant_id=command.tenant_id,
            command_id=command.command_id,
            receipt_sequence=sequence,
            phase=phase,
            result_code=result_code,
            result_summary={"round": command.target_input_round},
            run_id=run_id,
            run_generation=generation,
            accepted_at=now if phase in {"accepted", "completed"} else None,
            completed_at=now if phase in {"completed", "rejected"} else None,
            source_event_id=f"input:{command.command_id}:{phase}:{sequence}",
        )
    )
    await session.flush()


async def _audit_revision(
    session: AsyncSession,
    task: Task,
    command: TaskCommand,
    *,
    revision_id: UUID,
    round: int,
    input_digest: str,
    policy_versions: tuple[str, ...],
) -> None:
    now = datetime.now(UTC)
    summary: dict[str, object] = {
        "revision_id": str(revision_id),
        "round": round,
        "input_digest": input_digest,
    }
    session.add_all(
        [
            AuditEvent(
                id=uuid4(),
                tenant_id=task.tenant_id,
                organization_id=task.organization_id,
                workspace_id=task.workspace_id,
                actor_id=command.actor_id,
                actor_type="human",
                action="task:provide_input",
                object_type="input_revision",
                object_id=revision_id,
                before_summary=None,
                after_summary=summary,
                reason=str(command.payload.get("reason") or "Input revision"),
                result="success",
                policy_versions=list(policy_versions),
                schema_version=1,
                correlation_id=command.correlation_id,
                trace_id=command.trace_id,
                occurred_at=now,
            ),
            OutboxEvent(
                event_id=uuid4(),
                event_type="gridcrew.task.input_revision.v1",
                schema_version=1,
                tenant_id=task.tenant_id,
                organization_id=task.organization_id,
                workspace_id=task.workspace_id,
                actor_id=command.actor_id,
                actor_type="human",
                occurred_at=now,
                producer="gridcrew-worker-tool",
                correlation_id=command.correlation_id,
                causation_id=None,
                trace_id=command.trace_id,
                idempotency_key=f"input-revision:{command.command_id}",
                aggregate_type="task",
                aggregate_id=task.id,
                aggregate_version=round,
                payload={"aggregate_id": str(task.id), "result": summary},
                status="pending",
                attempt_count=0,
                available_at=now,
            ),
        ]
    )


def _digest(value: dict[str, object]) -> str:
    encoded = json.dumps(value, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(encoded.encode()).hexdigest()
