"""Authorization and append-only receipts for fixed Temporal lifecycle commands."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Literal, Self, cast
from uuid import NAMESPACE_URL, uuid4, uuid5

from gridcrew_application import (
    Action,
    AuthenticationMethod,
    AuthorizationRequest,
    AuthorizationService,
    ResourceAttributes,
    ResourceConflict,
    ResourceScope,
)
from gridcrew_contracts import (
    CommandProcessingResult,
    CompleteTaskRecoveryCommandInput,
    TaskLifecycleCommandMessage,
    TaskWorkflowInput,
)
from gridcrew_domain import ActorType
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from gridcrew_persistence.authorization import SqlAuthorizationReader, SqlSecurityAuditWriter
from gridcrew_persistence.command_lock import lock_command
from gridcrew_persistence.models import (
    ActivityOperation,
    AuditEvent,
    CommandReceipt,
    CompensationReceipt,
    ExecutionProjection,
    OutboxEvent,
    Principal,
    Task,
    TaskCommand,
    WorkflowExecutionChain,
    WorkflowExecutionRun,
)
from gridcrew_persistence.task_activities import (
    _digest,
    inspection_operation_id,
    inspection_request_hash,
)
from gridcrew_persistence.task_compensation import _compensation_result


class SqlTaskLifecycleStore:
    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], authorization: AuthorizationService
    ) -> None:
        self._sessions = sessions
        self._authorization = authorization

    @classmethod
    def from_engine(cls, engine: AsyncEngine) -> Self:
        return cls(
            async_sessionmaker(engine, expire_on_commit=False),
            AuthorizationService(
                SqlAuthorizationReader.from_engine(engine),
                SqlSecurityAuditWriter.from_engine(engine),
            ),
        )

    async def accept(
        self,
        message: TaskLifecycleCommandMessage,
        *,
        namespace: str,
        workflow_id: str,
        run_id: str,
        compensation_pending: bool = False,
    ) -> CommandProcessingResult:
        async with self._sessions() as session:
            command, task, latest = await _bound_command(
                session, message, namespace, workflow_id, run_id
            )
            if latest.phase in {"completed", "rejected"}:
                return _result(latest)
            principal = await session.get(Principal, command.actor_id)
            if principal is None:
                raise ResourceConflict("command principal missing")
            actor_type = ActorType(principal.actor_type)
            actor_id, organization_id, workspace_id = (
                command.actor_id,
                command.organization_id,
                command.workspace_id,
            )
            correlation_id, trace_id = command.correlation_id, command.trace_id
            projection = await session.scalar(
                select(ExecutionProjection).where(
                    ExecutionProjection.tenant_id == message.tenant_id,
                    ExecutionProjection.task_id == message.task_id,
                )
            )
            attributes = ResourceAttributes(
                owner_principal_id=task.owner_principal_id,
                status=projection.state if projection else "pending",
            )
        snapshot, authorization = await self._authorization.authorize_with_snapshot(
            principal_id=actor_id,
            actor_type=actor_type,
            authentication_method=AuthenticationMethod.TRUSTED_SYSTEM,
            tenant_id=message.tenant_id,
            request=AuthorizationRequest(
                action=_action(message.command_type),
                resource_type="task",
                resource_id=message.task_id,
                scope=ResourceScope(
                    message.tenant_id, organization_id=organization_id, workspace_id=workspace_id
                ),
            ),
            resource=attributes,
            source_fingerprint="internal:task-lifecycle-activity",
            correlation_id=correlation_id,
            trace_id=trace_id,
        )
        async with self._sessions() as session, session.begin():
            await lock_command(session, message.tenant_id, message.command_id)
            command, task, latest = await _bound_command(
                session, message, namespace, workflow_id, run_id
            )
            if latest.phase in {"completed", "rejected"}:
                return _result(latest)
            if (
                snapshot is None
                or not authorization.allowed
                or (
                    message.command_type == "resume_compensation"
                    and actor_type is not ActorType.HUMAN
                )
            ):
                return await _append(
                    session,
                    command,
                    latest,
                    "rejected",
                    "authorization_revoked",
                    {},
                    actor_type.value,
                    authorization.policy_versions,
                )
            chain = await session.scalar(
                select(WorkflowExecutionChain)
                .where(
                    WorkflowExecutionChain.tenant_id == message.tenant_id,
                    WorkflowExecutionChain.task_id == message.task_id,
                )
                .with_for_update()
            )
            run = await session.scalar(
                select(WorkflowExecutionRun).where(
                    WorkflowExecutionRun.tenant_id == message.tenant_id,
                    WorkflowExecutionRun.task_id == message.task_id,
                    WorkflowExecutionRun.run_id == run_id,
                )
            )
            if (
                chain is None
                or chain.current_run_id != run_id
                or run is None
                or run.close_status is not None
                or command.expires_at <= datetime.now(UTC)
                or task.version != command.expected_task_version
            ):
                return await _append(
                    session,
                    command,
                    latest,
                    "rejected",
                    "task_run_not_claimable",
                    {},
                    actor_type.value,
                    authorization.policy_versions,
                )
            if latest.accepted_at is None:
                projection = await session.scalar(
                    select(ExecutionProjection)
                    .where(
                        ExecutionProjection.tenant_id == message.tenant_id,
                        ExecutionProjection.task_id == message.task_id,
                    )
                    .with_for_update()
                )
                if (
                    projection is None
                    or projection.run_id != run_id
                    or (projection.chain_sequence != command.payload["expected_projection_version"])
                ):
                    return await _append(
                        session,
                        command,
                        latest,
                        "rejected",
                        "projection_changed",
                        {},
                        actor_type.value,
                        authorization.policy_versions,
                    )
            if message.command_type == "resume_compensation" and not compensation_pending:
                return await _append(
                    session,
                    command,
                    latest,
                    "rejected",
                    "step_not_recoverable",
                    {},
                    actor_type.value,
                    authorization.policy_versions,
                )
            if latest.accepted_at is not None:
                return CommandProcessingResult(
                    command_id=message.command_id,
                    phase="accepted",
                    result_code="command_accepted",
                    result_summary={},
                )
            return await _append(
                session,
                command,
                latest,
                "accepted",
                "command_accepted",
                {},
                actor_type.value,
                authorization.policy_versions,
            )

    async def finish_cancel(
        self,
        message: TaskLifecycleCommandMessage,
        *,
        namespace: str,
        workflow_id: str,
        run_id: str,
        cancel_event_id: int,
    ) -> CommandProcessingResult:
        """Called only by a trusted adapter after matching native exact-Run History."""
        if message.command_type != "cancel" or cancel_event_id < 1:
            raise ResourceConflict("invalid native cancellation proof")
        return await self._finish(
            message,
            namespace=namespace,
            workflow_id=workflow_id,
            run_id=run_id,
            code="cancel_requested",
            summary={"run_id": run_id, "cancel_event_id": cancel_event_id},
        )

    async def finish_recovery(
        self,
        request: CompleteTaskRecoveryCommandInput,
        *,
        namespace: str,
        workflow_id: str,
        run_id: str,
    ) -> CommandProcessingResult:
        if request.message.command_type != "resume_compensation":
            raise ResourceConflict("invalid recovery command")
        return await self._finish(
            request.message,
            namespace=namespace,
            workflow_id=workflow_id,
            run_id=run_id,
            code="compensation_resumed"
            if request.outcome == "compensated"
            else "compensation_retry_failed",
            summary={"run_id": run_id, "outcome": request.outcome},
            compensated=request.outcome == "compensated",
        )

    async def _finish(
        self,
        message: TaskLifecycleCommandMessage,
        *,
        namespace: str,
        workflow_id: str,
        run_id: str,
        code: str,
        summary: dict[str, object],
        compensated: bool = False,
    ) -> CommandProcessingResult:
        async with self._sessions() as session, session.begin():
            await lock_command(session, message.tenant_id, message.command_id)
            command, _, latest = await _bound_command(
                session, message, namespace, workflow_id, run_id
            )
            if latest.phase in {"completed", "rejected"}:
                return _result(latest)
            if latest.accepted_at is None:
                raise ResourceConflict("native completion has no accepted command")
            if compensated:
                task_request = TaskWorkflowInput(
                    tenant_id=message.tenant_id,
                    task_id=message.task_id,
                    correlation_id=command.correlation_id,
                    trace_id=command.trace_id,
                )
                operation_id = inspection_operation_id(task_request)
                operation = await session.scalar(
                    select(ActivityOperation).where(
                        ActivityOperation.tenant_id == message.tenant_id,
                        ActivityOperation.operation_id == operation_id,
                        ActivityOperation.task_id == message.task_id,
                    )
                )
                receipt = await session.scalar(
                    select(CompensationReceipt).where(
                        CompensationReceipt.tenant_id == message.tenant_id,
                        CompensationReceipt.task_id == message.task_id,
                        CompensationReceipt.original_operation_id == operation_id,
                        CompensationReceipt.action == "abandon_verification_delivery",
                        CompensationReceipt.result == "completed",
                    )
                )
                if operation is None or operation.state != "compensated" or receipt is None:
                    raise ResourceConflict("recovery has no verified compensation receipt")
                compensation_id = uuid5(
                    NAMESPACE_URL,
                    f"gridcrew/m2/{operation_id}/abandon_verification_delivery/v1",
                )
                result = _compensation_result(task_request, operation, compensation_id)
                expected_hash = _digest(
                    {
                        "tenant_id": str(message.tenant_id),
                        "task_id": str(message.task_id),
                        "original_operation_id": str(operation_id),
                        "action": "abandon_verification_delivery",
                    }
                )
                if (
                    operation.request_hash != inspection_request_hash(task_request, workflow_id)
                    or receipt.compensation_operation_id != compensation_id
                    or receipt.request_hash != expected_hash
                    or receipt.result_digest
                    != _digest(cast(dict[str, object], result.model_dump(mode="json")))
                ):
                    raise ResourceConflict("recovery compensation receipt cannot be verified")
                summary["compensation_operation_id"] = str(receipt.compensation_operation_id)
            principal = await session.get(Principal, command.actor_id)
            if principal is None:
                raise ResourceConflict("command principal missing")
            # This records an already verified effect; revocation must not erase it.
            return await _append(
                session, command, latest, "completed", code, summary, principal.actor_type, ()
            )


async def _bound_command(
    session: AsyncSession,
    message: TaskLifecycleCommandMessage,
    namespace: str,
    workflow_id: str,
    run_id: str,
) -> tuple[TaskCommand, Task, CommandReceipt]:
    command = await session.scalar(
        select(TaskCommand).where(
            TaskCommand.tenant_id == message.tenant_id,
            TaskCommand.command_id == message.command_id,
        )
    )
    task = await session.scalar(
        select(Task).where(
            Task.tenant_id == message.tenant_id,
            Task.id == message.task_id,
        )
    )
    chain = await session.scalar(
        select(WorkflowExecutionChain).where(
            WorkflowExecutionChain.tenant_id == message.tenant_id,
            WorkflowExecutionChain.task_id == message.task_id,
            WorkflowExecutionChain.namespace == namespace,
            WorkflowExecutionChain.workflow_id == workflow_id,
        )
    )
    run = await session.scalar(
        select(WorkflowExecutionRun).where(
            WorkflowExecutionRun.tenant_id == message.tenant_id,
            WorkflowExecutionRun.task_id == message.task_id,
            WorkflowExecutionRun.run_id == run_id,
        )
    )
    latest = await session.scalar(
        select(CommandReceipt)
        .where(
            CommandReceipt.tenant_id == message.tenant_id,
            CommandReceipt.command_id == message.command_id,
        )
        .order_by(CommandReceipt.receipt_sequence.desc())
        .limit(1)
    )
    if (
        command is None
        or task is None
        or chain is None
        or run is None
        or latest is None
        or command.task_id != message.task_id
        or command.command_type != message.command_type
        or command.organization_id != task.organization_id
        or command.workspace_id != task.workspace_id
        or latest.run_id != run_id
        or latest.run_generation != run.run_generation
        or command.target_input_round is not None
        or command.target_approval_round is not None
    ):
        raise ResourceConflict("lifecycle command is not bound to this Task Run")
    digest = hashlib.sha256(
        json.dumps(
            {
                "task_id": str(task.id),
                "organization_id": str(task.organization_id),
                "workspace_id": str(task.workspace_id),
                "command_type": command.command_type,
                "command_id": str(command.command_id),
                "actor_id": str(command.actor_id),
                "payload": command.payload,
            },
            default=str,
            separators=(",", ":"),
            sort_keys=True,
        ).encode()
    ).hexdigest()
    if (
        digest != command.payload_hash
        or set(command.payload) != {"reason", "expected_projection_version"}
        or type(command.payload["expected_projection_version"]) is not int
    ):
        raise ResourceConflict("lifecycle command digest or payload is invalid")
    return command, task, latest


def _action(command_type: str) -> str:
    return Action.TASK_CANCEL.value if command_type == "cancel" else Action.TASK_RECOVER.value


def _result(receipt: CommandReceipt) -> CommandProcessingResult:
    return CommandProcessingResult(
        command_id=receipt.command_id,
        phase=cast(Literal["accepted", "completed", "rejected"], receipt.phase),
        result_code=receipt.result_code or "command_accepted",
        result_summary=receipt.result_summary,
    )


async def _append(
    session: AsyncSession,
    command: TaskCommand,
    latest: CommandReceipt,
    phase: str,
    code: str,
    summary: dict[str, object],
    actor_type: str,
    policy_versions: tuple[str, ...],
) -> CommandProcessingResult:
    now = datetime.now(UTC)
    sequence = latest.receipt_sequence + 1
    receipt = CommandReceipt(
        tenant_id=command.tenant_id,
        command_id=command.command_id,
        receipt_sequence=sequence,
        phase=phase,
        result_code=code,
        result_summary=summary,
        run_id=latest.run_id,
        run_generation=latest.run_generation,
        accepted_at=latest.accepted_at or (now if phase == "accepted" else None),
        completed_at=now if phase in {"completed", "rejected"} else None,
        source_event_id=f"lifecycle:{command.command_id}:{phase}:{sequence}",
    )
    session.add_all(
        [
            receipt,
            AuditEvent(
                id=uuid4(),
                tenant_id=command.tenant_id,
                organization_id=command.organization_id,
                workspace_id=command.workspace_id,
                actor_id=command.actor_id,
                actor_type=actor_type,
                action=_action(command.command_type),
                object_type="task_command",
                object_id=command.command_id,
                before_summary=None,
                after_summary={"phase": phase, "code": code, **summary},
                reason=str(command.payload["reason"]),
                result="denied" if phase == "rejected" else "success",
                policy_versions=list(policy_versions),
                schema_version=1,
                correlation_id=command.correlation_id,
                trace_id=command.trace_id,
                occurred_at=now,
            ),
            OutboxEvent(
                event_id=uuid4(),
                event_type="gridcrew.task.lifecycle_command.v1",
                schema_version=1,
                tenant_id=command.tenant_id,
                organization_id=command.organization_id,
                workspace_id=command.workspace_id,
                actor_id=command.actor_id,
                actor_type=actor_type,
                occurred_at=now,
                producer="gridcrew-worker-tool",
                correlation_id=command.correlation_id,
                causation_id=None,
                trace_id=command.trace_id,
                idempotency_key=f"lifecycle:{command.command_id}:{phase}:{sequence}",
                aggregate_type="task_command",
                aggregate_id=command.command_id,
                aggregate_version=sequence,
                payload={
                    "aggregate_id": str(command.command_id),
                    "result": {"phase": phase, "code": code, **summary},
                },
                status="pending",
                attempt_count=0,
                available_at=now,
            ),
        ]
    )
    await session.flush()
    return _result(receipt)
