"""Tenant-scoped command, receipt, and Temporal Update outbox facts."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import UUID, uuid4

from gridcrew_application import (
    ActorContext,
    ApprovalDetailRecord,
    ApprovalRoundRecord,
    CommandReceiptRecord,
    IdempotencyConflict,
    InputRequestDetailRecord,
    InputRequestRecord,
    InputRevisionRecord,
    MutationMetadata,
    ResourceConflict,
    ResourceNotFound,
    TaskRecord,
    UpdateDeliveryResult,
    UpdateDispatch,
)
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import and_, or_, select, true
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from gridcrew_persistence.change_log import append_change
from gridcrew_persistence.command_lock import lock_command
from gridcrew_persistence.evaluation_dispatch_scope import EvaluationDispatchScope
from gridcrew_persistence.models import (
    Approval,
    ApprovalDecision,
    ApprovalRound,
    CommandReceipt,
    ExecutionProjection,
    InputRequest,
    InputRevision,
    Task,
    TaskCommand,
    TemporalDispatchRecord,
    WorkflowExecutionChain,
    WorkflowExecutionRun,
)


class SqlTaskCommandStore:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        evaluation_scope: EvaluationDispatchScope | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._evaluation_scope = evaluation_scope

    @classmethod
    def from_engine(
        cls, engine: AsyncEngine, *, evaluation_scope: EvaluationDispatchScope | None = None
    ) -> SqlTaskCommandStore:
        return cls(
            async_sessionmaker(engine, expire_on_commit=False), evaluation_scope=evaluation_scope
        )

    async def list_input_requests(
        self, tenant_id: UUID, task_id: UUID
    ) -> tuple[InputRequestDetailRecord, ...]:
        async with self._session_factory() as session:
            requests = (
                await session.scalars(
                    select(InputRequest)
                    .where(InputRequest.tenant_id == tenant_id, InputRequest.task_id == task_id)
                    .order_by(InputRequest.round)
                    .limit(100)
                )
            ).all()
            result = []
            for request in requests:
                revisions = (
                    await session.scalars(
                        select(InputRevision)
                        .where(
                            InputRevision.tenant_id == tenant_id,
                            InputRevision.request_id == request.id,
                        )
                        .order_by(InputRevision.revision)
                    )
                ).all()
                result.append(
                    InputRequestDetailRecord(
                        request=_input_request_record(request),
                        revisions=tuple(_input_revision_record(item) for item in revisions),
                    )
                )
            return tuple(result)

    async def list_approvals(
        self, tenant_id: UUID, principal_id: UUID
    ) -> tuple[ApprovalDetailRecord, ...]:
        async with self._session_factory() as session:
            approvals = (
                await session.scalars(
                    select(Approval)
                    .where(
                        Approval.tenant_id == tenant_id,
                        Approval.id.in_(
                            select(ApprovalRound.approval_id).where(
                                ApprovalRound.tenant_id == tenant_id,
                                ApprovalRound.approver_principal_id == principal_id,
                            )
                        ),
                    )
                    .order_by(Approval.created_at.desc())
                    .limit(100)
                )
            ).all()
            return tuple([await _approval_detail(session, value) for value in approvals])

    async def get_approval(self, tenant_id: UUID, approval_id: UUID) -> ApprovalDetailRecord | None:
        async with self._session_factory() as session:
            approval = await session.scalar(
                select(Approval).where(Approval.tenant_id == tenant_id, Approval.id == approval_id)
            )
            return await _approval_detail(session, approval) if approval is not None else None

    async def get_input_request(
        self, tenant_id: UUID, task_id: UUID, round: int
    ) -> InputRequestRecord | None:
        async with self._session_factory() as session:
            request = await session.scalar(
                select(InputRequest).where(
                    InputRequest.tenant_id == tenant_id,
                    InputRequest.task_id == task_id,
                    InputRequest.round == round,
                )
            )
            return _input_request_record(request) if request is not None else None

    async def get_approval_round(
        self, tenant_id: UUID, approval_id: UUID, round: int
    ) -> ApprovalRoundRecord | None:
        async with self._session_factory() as session:
            row = (
                await session.execute(
                    select(ApprovalRound, Approval.task_id)
                    .join(
                        Approval,
                        (Approval.tenant_id == ApprovalRound.tenant_id)
                        & (Approval.id == ApprovalRound.approval_id),
                    )
                    .where(
                        ApprovalRound.tenant_id == tenant_id,
                        ApprovalRound.approval_id == approval_id,
                        ApprovalRound.round == round,
                    )
                )
            ).one_or_none()
            if row is None:
                return None
            item, task_id = row
            return _approval_round_record(item, task_id)

    async def persist_command(
        self,
        *,
        context: ActorContext,
        task: TaskRecord,
        command_id: UUID,
        command_type: str,
        target_input_round: int | None,
        target_approval_round: int | None,
        approval_id: UUID | None,
        payload: dict[str, object],
        metadata: MutationMetadata,
    ) -> CommandReceiptRecord:
        try:
            async with self._session_factory() as session, session.begin():
                await lock_command(session, context.tenant_id, command_id)
                existing = await session.scalar(
                    select(TaskCommand).where(
                        TaskCommand.tenant_id == context.tenant_id,
                        TaskCommand.command_id == command_id,
                    )
                )
                if existing is not None:
                    if (
                        existing.task_id != task.id
                        or existing.actor_id != context.principal_id
                        or existing.command_type != command_type
                        or existing.target_input_round != target_input_round
                        or existing.target_approval_round != target_approval_round
                        or existing.payload_hash != metadata.request_digest
                    ):
                        raise IdempotencyConflict("command_id was reused with different contents")
                    return await _latest_receipt(session, existing)

                persisted_task = await session.scalar(
                    select(Task).where(Task.tenant_id == context.tenant_id, Task.id == task.id)
                )
                if (
                    persisted_task is None
                    or persisted_task.organization_id != task.organization_id
                    or persisted_task.workspace_id != task.workspace_id
                    or persisted_task.version != task.version
                ):
                    raise ResourceConflict(
                        "task scope or version changed before command persistence"
                    )
                chain = await session.scalar(
                    select(WorkflowExecutionChain).where(
                        WorkflowExecutionChain.tenant_id == context.tenant_id,
                        WorkflowExecutionChain.task_id == task.id,
                    )
                )
                if chain is None:
                    raise ResourceConflict("task Workflow has not started")
                now = datetime.now(UTC)
                if command_type == "provide_input":
                    target_id, workflow_id, deadline_at = await _input_target(
                        session,
                        context=context,
                        task=task,
                        round=target_input_round,
                        now=now,
                        workflow_id=chain.workflow_id,
                        expected_schema_checksum=payload.get("input_request_checksum"),
                    )
                    dispatch_payload: dict[str, object] = {
                        "schema_version": 1,
                        "kind": "provide_input",
                        "tenant_id": str(context.tenant_id),
                        "task_id": str(task.id),
                        "command_id": str(command_id),
                        "round": target_input_round,
                        "workflow_id": workflow_id,
                        "correlation_id": context.correlation_id,
                        "trace_id": context.trace_id,
                    }
                elif command_type == "approval_decide":
                    target_id, workflow_id, deadline_at = await _approval_target(
                        session,
                        context=context,
                        task=task,
                        approval_id=approval_id,
                        round=target_approval_round,
                        now=now,
                        expected_subject_digest=payload.get("subject_digest"),
                    )
                    dispatch_payload = {
                        "schema_version": 1,
                        "kind": "approval_decide",
                        "tenant_id": str(context.tenant_id),
                        "task_id": str(task.id),
                        "approval_id": str(approval_id),
                        "command_id": str(command_id),
                        "round": target_approval_round,
                        "workflow_id": workflow_id,
                        "correlation_id": context.correlation_id,
                        "trace_id": context.trace_id,
                    }
                elif command_type in {"cancel", "resume_compensation"}:
                    projection = await session.scalar(
                        select(ExecutionProjection)
                        .where(
                            ExecutionProjection.tenant_id == context.tenant_id,
                            ExecutionProjection.task_id == task.id,
                        )
                        .with_for_update()
                    )
                    run = await session.scalar(
                        select(WorkflowExecutionRun).where(
                            WorkflowExecutionRun.tenant_id == context.tenant_id,
                            WorkflowExecutionRun.task_id == task.id,
                            WorkflowExecutionRun.run_id == chain.current_run_id,
                        )
                    )
                    if (
                        target_input_round is not None
                        or target_approval_round is not None
                        or approval_id is not None
                        or projection is None
                        or run is None
                        or run.close_status is not None
                        or projection.run_id != chain.current_run_id
                        or projection.chain_sequence != payload.get("expected_projection_version")
                    ):
                        raise ResourceConflict("task execution or projection version changed")
                    target_id, workflow_id = task.id, chain.workflow_id
                    deadline_at = now + timedelta(minutes=15)
                    dispatch_payload = {
                        "schema_version": 1,
                        "kind": command_type,
                        "tenant_id": str(context.tenant_id),
                        "task_id": str(task.id),
                        "command_id": str(command_id),
                        "workflow_id": workflow_id,
                        "run_id": chain.current_run_id,
                        "correlation_id": context.correlation_id,
                        "trace_id": context.trace_id,
                    }
                else:
                    raise ResourceConflict("unsupported task command type")
                if context.trace_parent is not None:
                    dispatch_payload["trace_parent"] = context.trace_parent
                command = TaskCommand(
                    tenant_id=context.tenant_id,
                    command_id=command_id,
                    schema_version=1,
                    task_id=task.id,
                    command_type=command_type,
                    target_input_round=target_input_round,
                    target_approval_round=target_approval_round,
                    expected_task_version=task.version,
                    actor_id=context.principal_id,
                    organization_id=task.organization_id,
                    workspace_id=task.workspace_id,
                    payload=payload,
                    payload_hash=metadata.request_digest,
                    correlation_id=context.correlation_id,
                    trace_id=context.trace_id,
                    expires_at=deadline_at,
                )
                receipt = CommandReceipt(
                    tenant_id=context.tenant_id,
                    command_id=command_id,
                    receipt_sequence=1,
                    phase="persisted",
                    result_code=None,
                    result_summary={},
                    run_id=chain.current_run_id,
                    run_generation=chain.current_generation,
                    accepted_at=None,
                    completed_at=None,
                    source_event_id=f"command:persisted:{context.tenant_id}:{command_id}",
                )
                dispatch = TemporalDispatchRecord(
                    id=uuid4(),
                    tenant_id=context.tenant_id,
                    kind="update",
                    target_id=target_id,
                    command_id=command_id,
                    payload=dispatch_payload,
                    payload_hash=_digest(dispatch_payload),
                    actor_id=context.principal_id,
                    expires_at=deadline_at,
                    status="pending",
                    attempt_count=0,
                    available_at=now,
                )
                session.add(command)
                # No ORM relationship orders these inserts; the immutable receipt
                # has a real FK to the command and must follow its durable row.
                await session.flush()
                session.add_all([receipt, dispatch])
                await session.flush()
                await append_change(
                    session,
                    context=context,
                    metadata=metadata,
                    object_type="task_command",
                    object_id=command_id,
                    object_version=1,
                    result={
                        "command_id": str(command_id),
                        "task_id": str(task.id),
                        "command_type": command_type,
                        "phase": "persisted",
                    },
                    before=None,
                    organization_id=task.organization_id,
                    workspace_id=task.workspace_id,
                )
                return _receipt_record(command, receipt)
        except IntegrityError as error:
            if getattr(error.orig, "sqlstate", None) == "23505":
                raise IdempotencyConflict(
                    "command_id conflicts with an existing command"
                ) from error
            raise

    async def get_receipt(
        self, tenant_id: UUID, task_id: UUID, command_id: UUID
    ) -> CommandReceiptRecord | None:
        async with self._session_factory() as session:
            command = await session.scalar(
                select(TaskCommand).where(
                    TaskCommand.tenant_id == tenant_id,
                    TaskCommand.task_id == task_id,
                    TaskCommand.command_id == command_id,
                )
            )
            return await _latest_receipt(session, command) if command is not None else None

    async def claim_updates(
        self,
        *,
        worker_id: str,
        now: datetime,
        lease_duration: timedelta,
        batch_size: int,
    ) -> tuple[UpdateDispatch, ...]:
        async with self._session_factory() as session, session.begin():
            records = (
                await session.scalars(
                    select(TemporalDispatchRecord)
                    .where(
                        TemporalDispatchRecord.kind == "update",
                        self._evaluation_scope.commands()
                        if self._evaluation_scope is not None
                        else true(),
                        or_(
                            and_(
                                TemporalDispatchRecord.status.in_(("pending", "outcome_unknown")),
                                TemporalDispatchRecord.available_at <= now,
                            ),
                            and_(
                                TemporalDispatchRecord.status == "leased",
                                TemporalDispatchRecord.lease_expires_at <= now,
                            ),
                        ),
                    )
                    .order_by(
                        TemporalDispatchRecord.available_at,
                        TemporalDispatchRecord.created_at,
                        TemporalDispatchRecord.id,
                    )
                    .limit(batch_size)
                    .with_for_update(skip_locked=True)
                )
            ).all()
            claimed: list[UpdateDispatch] = []
            for record in records:
                command = await session.scalar(
                    select(TaskCommand).where(
                        TaskCommand.tenant_id == record.tenant_id,
                        TaskCommand.command_id == record.command_id,
                    )
                )
                if command is None:
                    record.status = "quarantined"
                    record.last_error_code = "command_fact_missing"
                    continue
                terminal_receipt = await _terminal_command_receipt(session, command)
                if terminal_receipt is not None:
                    record.status = (
                        "acknowledged" if terminal_receipt.phase == "completed" else "rejected"
                    )
                    record.lease_owner = None
                    record.lease_expires_at = None
                    continue
                closed_code = await _closed_target_code(session, command)
                if closed_code is not None:
                    await lock_command(session, command.tenant_id, command.command_id)
                    await _append_dispatch_receipt(
                        session,
                        command,
                        phase="rejected",
                        result_code=closed_code,
                        summary={"reason": closed_code},
                        source_event_id=f"dispatch:target-closed:{record.id}",
                        now=now,
                    )
                    record.status = "rejected"
                    record.last_error_code = closed_code
                    continue
                if (
                    command.actor_id != record.actor_id
                    or str(record.tenant_id) != record.payload.get("tenant_id")
                    or str(command.task_id) != record.payload.get("task_id")
                    or command.command_type != record.payload.get("kind")
                    or record.payload.get("command_id") != str(command.command_id)
                    or not isinstance(record.payload.get("workflow_id"), str)
                    or (
                        record.target_id != command.task_id
                        if command.command_type != "approval_decide"
                        else str(record.target_id) != command.payload.get("approval_id")
                    )
                ):
                    record.status = "quarantined"
                    record.last_error_code = "update_dispatch_identity_invalid"
                    continue
                if command.command_type == "provide_input":
                    chain = await session.scalar(
                        select(WorkflowExecutionChain).where(
                            WorkflowExecutionChain.tenant_id == command.tenant_id,
                            WorkflowExecutionChain.task_id == command.task_id,
                        )
                    )
                    target_valid = (
                        chain is not None
                        and record.payload["workflow_id"] == chain.workflow_id
                        and record.payload.get("round") == command.target_input_round
                    )
                elif command.command_type in {"cancel", "resume_compensation"}:
                    chain = await session.scalar(
                        select(WorkflowExecutionChain).where(
                            WorkflowExecutionChain.tenant_id == command.tenant_id,
                            WorkflowExecutionChain.task_id == command.task_id,
                        )
                    )
                    receipt = await _latest_receipt(session, command)
                    target_valid = (
                        chain is not None
                        and record.payload["workflow_id"] == chain.workflow_id
                        and record.payload.get("run_id") == receipt.run_id
                        and receipt.run_generation <= chain.current_generation
                    )
                else:
                    approval_round = await session.scalar(
                        select(ApprovalRound).where(
                            ApprovalRound.tenant_id == command.tenant_id,
                            ApprovalRound.approval_id == record.target_id,
                            ApprovalRound.round == command.target_approval_round,
                        )
                    )
                    target_valid = (
                        approval_round is not None
                        and record.payload["workflow_id"] == approval_round.child_workflow_id
                        and record.payload.get("round") == command.target_approval_round
                        and record.payload.get("approval_id") == str(record.target_id)
                    )
                if not target_valid:
                    record.status = "quarantined"
                    record.last_error_code = "update_dispatch_target_invalid"
                    continue
                record.status = "leased"
                record.attempt_count += 1
                record.lease_owner = worker_id
                record.lease_expires_at = now + lease_duration
                claimed.append(
                    UpdateDispatch(
                        id=record.id,
                        tenant_id=record.tenant_id,
                        task_id=command.task_id,
                        command_id=record.command_id,
                        command_type=command.command_type,
                        workflow_id=str(record.payload["workflow_id"]),
                        payload=record.payload,
                        payload_hash=record.payload_hash,
                        attempt_count=record.attempt_count,
                        expires_at=record.expires_at,
                    )
                )
            await session.flush()
            return tuple(claimed)

    async def acknowledge_update(
        self,
        *,
        dispatch_id: UUID,
        worker_id: str,
        result: UpdateDeliveryResult,
        now: datetime,
    ) -> None:
        async with self._session_factory() as session, session.begin():
            dispatch = await _leased_update(session, dispatch_id, worker_id)
            if dispatch is None:
                return
            await lock_command(session, dispatch.tenant_id, dispatch.command_id)
            command = await session.scalar(
                select(TaskCommand).where(
                    TaskCommand.tenant_id == dispatch.tenant_id,
                    TaskCommand.command_id == dispatch.command_id,
                )
            )
            if command is None:
                dispatch.status = "quarantined"
                dispatch.last_error_code = "command_fact_missing"
                return
            terminal_receipt = await _terminal_command_receipt(session, command)
            if terminal_receipt is None and result.phase == "rejected":
                await _append_dispatch_receipt(
                    session,
                    command,
                    phase="rejected",
                    result_code=result.result_code,
                    summary=result.result_summary,
                    source_event_id=f"dispatch:update-rejected:{dispatch.id}",
                    now=now,
                )
            elif terminal_receipt is None:
                dispatch.status = "outcome_unknown"
                dispatch.last_error_code = "completed_update_has_no_durable_receipt"
                dispatch.available_at = now + timedelta(seconds=1)
                dispatch.lease_owner = None
                dispatch.lease_expires_at = None
                return
            elif (
                result.phase != terminal_receipt.phase
                or result.result_code != terminal_receipt.result_code
            ):
                dispatch.status = "quarantined"
                dispatch.last_error_code = "update_result_receipt_mismatch"
                dispatch.lease_owner = None
                dispatch.lease_expires_at = None
                return
            dispatch.status = "acknowledged" if result.phase == "completed" else "rejected"
            dispatch.temporal_request_id = str(dispatch.command_id)
            dispatch.last_error_code = None
            dispatch.lease_owner = None
            dispatch.lease_expires_at = None
            await session.flush()

    async def mark_update_failed(
        self,
        *,
        dispatch_id: UUID,
        worker_id: str,
        error_code: str,
        now: datetime,
        outcome_unknown: bool,
        terminal: bool,
    ) -> str:
        async with self._session_factory() as session, session.begin():
            dispatch = await _leased_update(session, dispatch_id, worker_id)
            if dispatch is None:
                return "lease_lost"
            await lock_command(session, dispatch.tenant_id, dispatch.command_id)
            command = await session.scalar(
                select(TaskCommand).where(
                    TaskCommand.tenant_id == dispatch.tenant_id,
                    TaskCommand.command_id == dispatch.command_id,
                )
            )
            if command is None:
                dispatch.status = "quarantined"
            else:
                existing = await _terminal_command_receipt(session, command)
                if existing is not None:
                    dispatch.status = (
                        "acknowledged" if existing.phase == "completed" else "rejected"
                    )
                elif closed_code := await _closed_target_code(session, command):
                    await _append_dispatch_receipt(
                        session,
                        command,
                        phase="rejected",
                        result_code=closed_code,
                        summary={"reason": closed_code},
                        source_event_id=f"dispatch:target-closed:{dispatch.id}",
                        now=now,
                    )
                    dispatch.status = "rejected"
                elif terminal:
                    await _append_dispatch_receipt(
                        session,
                        command,
                        phase="rejected",
                        result_code=error_code,
                        summary={"reason": error_code},
                        source_event_id=f"dispatch:update-failed:{dispatch.id}",
                        now=now,
                    )
                    dispatch.status = "rejected"
                elif outcome_unknown:
                    latest = await _latest_receipt(session, command)
                    if latest.phase not in {"delivery_unknown", "completed", "rejected"}:
                        await _append_dispatch_receipt(
                            session,
                            command,
                            phase="delivery_unknown",
                            result_code=error_code,
                            summary={"reason": error_code},
                            source_event_id=f"dispatch:update-outcome-unknown:{dispatch.id}",
                            now=now,
                        )
                    if dispatch.expires_at <= now and dispatch.attempt_count >= 5:
                        dispatch.status = "quarantined"
                    else:
                        dispatch.status = "outcome_unknown"
                        dispatch.available_at = now + timedelta(seconds=1)
                elif dispatch.attempt_count >= 5:
                    dispatch.status = "quarantined"
                else:
                    dispatch.status = "pending"
                    dispatch.available_at = now + timedelta(
                        seconds=min(2 ** max(dispatch.attempt_count - 1, 0), 30)
                    )
            dispatch.last_error_code = error_code
            dispatch.lease_owner = None
            dispatch.lease_expires_at = None
            await session.flush()
            return dispatch.status


async def _leased_update(
    session: AsyncSession, dispatch_id: UUID, worker_id: str
) -> TemporalDispatchRecord | None:
    return cast(
        TemporalDispatchRecord | None,
        await session.scalar(
            select(TemporalDispatchRecord)
            .where(
                TemporalDispatchRecord.id == dispatch_id,
                TemporalDispatchRecord.kind == "update",
                TemporalDispatchRecord.status == "leased",
                TemporalDispatchRecord.lease_owner == worker_id,
            )
            .with_for_update()
        ),
    )


async def _terminal_command_receipt(
    session: AsyncSession, command: TaskCommand
) -> CommandReceipt | None:
    return cast(
        CommandReceipt | None,
        await session.scalar(
            select(CommandReceipt)
            .where(
                CommandReceipt.tenant_id == command.tenant_id,
                CommandReceipt.command_id == command.command_id,
                CommandReceipt.phase.in_(("completed", "rejected")),
            )
            .order_by(CommandReceipt.receipt_sequence.desc())
            .limit(1)
        ),
    )


async def _closed_target_code(session: AsyncSession, command: TaskCommand) -> str | None:
    if command.command_type in {"cancel", "resume_compensation"}:
        latest = await _latest_receipt(session, command)
        accepted = await session.scalar(
            select(CommandReceipt.receipt_sequence)
            .where(
                CommandReceipt.tenant_id == command.tenant_id,
                CommandReceipt.command_id == command.command_id,
                CommandReceipt.phase == "accepted",
            )
            .limit(1)
        )
        # An accepted command may have lost its final reply. Only the trusted
        # Temporal adapter may repair it from exact-Run History, even after close.
        if accepted is not None:
            return None
        run = await session.scalar(
            select(WorkflowExecutionRun).where(
                WorkflowExecutionRun.tenant_id == command.tenant_id,
                WorkflowExecutionRun.task_id == command.task_id,
                WorkflowExecutionRun.run_id == latest.run_id,
            )
        )
        return "task_run_closed" if run and run.close_status is not None else None
    if command.command_type == "approval_decide":
        approval_id = command.payload.get("approval_id")
        if not isinstance(approval_id, str) or command.target_approval_round is None:
            return "approval_target_invalid"
        winner = await session.scalar(
            select(ApprovalDecision.command_id).where(
                ApprovalDecision.tenant_id == command.tenant_id,
                ApprovalDecision.approval_id == UUID(approval_id),
                ApprovalDecision.round == command.target_approval_round,
            )
        )
        if winner is not None:
            return None if winner == command.command_id else "approval_round_closed"
        round_record = await session.scalar(
            select(ApprovalRound).where(
                ApprovalRound.tenant_id == command.tenant_id,
                ApprovalRound.approval_id == UUID(approval_id),
                ApprovalRound.round == command.target_approval_round,
            )
        )
        return (
            "approval_round_closed"
            if round_record and round_record.status_view != "pending"
            else None
        )
    if command.command_type == "provide_input" and command.target_input_round is not None:
        request = await session.scalar(
            select(InputRequest).where(
                InputRequest.tenant_id == command.tenant_id,
                InputRequest.task_id == command.task_id,
                InputRequest.round == command.target_input_round,
            )
        )
        return "input_round_closed" if request and request.close_reason is not None else None
    return None


async def _append_dispatch_receipt(
    session: AsyncSession,
    command: TaskCommand,
    *,
    phase: str,
    result_code: str | None,
    summary: dict[str, object],
    source_event_id: str,
    now: datetime,
) -> None:
    latest = await session.scalar(
        select(CommandReceipt)
        .where(
            CommandReceipt.tenant_id == command.tenant_id,
            CommandReceipt.command_id == command.command_id,
        )
        .order_by(CommandReceipt.receipt_sequence.desc())
        .limit(1)
    )
    if latest is None:
        raise ResourceConflict("command has no persisted receipt")
    session.add(
        CommandReceipt(
            tenant_id=command.tenant_id,
            command_id=command.command_id,
            receipt_sequence=latest.receipt_sequence + 1,
            phase=phase,
            result_code=result_code,
            result_summary=summary,
            run_id=latest.run_id,
            run_generation=latest.run_generation,
            accepted_at=latest.accepted_at,
            completed_at=now if phase in {"completed", "rejected"} else None,
            source_event_id=source_event_id,
        )
    )
    await session.flush()


async def _input_target(
    session: AsyncSession,
    *,
    context: ActorContext,
    task: TaskRecord,
    round: int | None,
    now: datetime,
    workflow_id: str,
    expected_schema_checksum: object = None,
) -> tuple[UUID, str, datetime]:
    if round is None:
        raise ResourceConflict("input command has no target round")
    request = await session.scalar(
        select(InputRequest)
        .where(
            InputRequest.tenant_id == context.tenant_id,
            InputRequest.task_id == task.id,
            InputRequest.round == round,
        )
        .with_for_update()
    )
    if request is None:
        raise ResourceNotFound("input request not found")
    if (
        request.close_reason is not None
        or request.deadline_at <= now
        or request.assignee_principal_id != context.principal_id
    ):
        raise ResourceConflict("input request is no longer claimable")
    if expected_schema_checksum is not None and expected_schema_checksum != payload_checksum(
        request.schema
    ):
        raise ResourceConflict("input request schema changed before command persistence")
    return task.id, workflow_id, request.deadline_at


async def _approval_target(
    session: AsyncSession,
    *,
    context: ActorContext,
    task: TaskRecord,
    approval_id: UUID | None,
    round: int | None,
    now: datetime,
    expected_subject_digest: object,
) -> tuple[UUID, str, datetime]:
    if approval_id is None or round is None:
        raise ResourceConflict("approval command has no target round")
    row = (
        await session.execute(
            select(ApprovalRound, Approval.task_id)
            .join(
                Approval,
                (Approval.tenant_id == ApprovalRound.tenant_id)
                & (Approval.id == ApprovalRound.approval_id),
            )
            .where(
                ApprovalRound.tenant_id == context.tenant_id,
                ApprovalRound.approval_id == approval_id,
                ApprovalRound.round == round,
            )
            .with_for_update(of=ApprovalRound)
        )
    ).one_or_none()
    if row is None:
        raise ResourceNotFound("approval round not found")
    approval, approval_task_id = row
    winner = await session.scalar(
        select(ApprovalDecision.id).where(
            ApprovalDecision.tenant_id == context.tenant_id,
            ApprovalDecision.approval_id == approval_id,
            ApprovalDecision.round == round,
        )
    )
    if (
        approval_task_id != task.id
        or approval.status_view != "pending"
        or approval.deadline_at <= now
        or approval.approver_principal_id != context.principal_id
        or approval.subject_digest != expected_subject_digest
        or winner is not None
    ):
        raise ResourceConflict("approval round is no longer claimable")
    return approval_id, approval.child_workflow_id, approval.deadline_at


async def _latest_receipt(session: AsyncSession, command: TaskCommand) -> CommandReceiptRecord:
    receipt = await session.scalar(
        select(CommandReceipt)
        .where(
            CommandReceipt.tenant_id == command.tenant_id,
            CommandReceipt.command_id == command.command_id,
        )
        .order_by(CommandReceipt.receipt_sequence.desc())
        .limit(1)
    )
    if receipt is None:
        raise ResourceConflict("command has no persisted receipt")
    return _receipt_record(command, receipt)


def _input_request_record(value: InputRequest) -> InputRequestRecord:
    return InputRequestRecord(
        id=value.id,
        task_id=value.task_id,
        round=value.round,
        schema=value.schema,
        baseline_input_digest=value.baseline_input_digest,
        assignee_principal_id=value.assignee_principal_id,
        deadline_at=value.deadline_at,
        close_reason=value.close_reason,
        closed_at=value.closed_at,
    )


def _input_revision_record(value: InputRevision) -> InputRevisionRecord:
    return InputRevisionRecord(
        id=value.id,
        request_id=value.request_id,
        round=value.round,
        revision=value.revision,
        submitted_by=value.submitted_by,
        values=value.values,
        input_digest=value.input_digest,
        created_at=value.created_at,
    )


async def _approval_detail(session: AsyncSession, approval: Approval) -> ApprovalDetailRecord:
    rounds = (
        await session.scalars(
            select(ApprovalRound)
            .where(
                ApprovalRound.tenant_id == approval.tenant_id,
                ApprovalRound.approval_id == approval.id,
            )
            .order_by(ApprovalRound.round)
        )
    ).all()
    decisions = (
        await session.scalars(
            select(ApprovalDecision).where(
                ApprovalDecision.tenant_id == approval.tenant_id,
                ApprovalDecision.approval_id == approval.id,
            )
        )
    ).all()
    winner = {item.round: item.decision for item in decisions}
    return ApprovalDetailRecord(
        id=approval.id,
        task_id=approval.task_id,
        approval_type=approval.approval_type,
        rounds=tuple(
            _approval_round_record(item, approval.task_id, winner.get(item.round))
            for item in rounds
        ),
    )


def _approval_round_record(
    value: ApprovalRound, task_id: UUID, decision: str | None = None
) -> ApprovalRoundRecord:
    return ApprovalRoundRecord(
        approval_id=value.approval_id,
        task_id=task_id,
        round=value.round,
        target_action=value.target_action,
        subject_digest=value.subject_digest,
        risk_level=value.risk_level,
        approver_principal_id=value.approver_principal_id,
        escalation_principal_id=value.escalation_principal_id,
        deadline_at=value.deadline_at,
        status_view=value.status_view,
        decision=decision,
    )


def _receipt_record(command: TaskCommand, receipt: CommandReceipt) -> CommandReceiptRecord:
    return CommandReceiptRecord(
        tenant_id=command.tenant_id,
        task_id=command.task_id,
        command_id=command.command_id,
        command_type=command.command_type,
        target_input_round=command.target_input_round,
        target_approval_round=command.target_approval_round,
        phase=receipt.phase,
        result_code=receipt.result_code,
        result_summary=receipt.result_summary,
        run_id=receipt.run_id,
        run_generation=receipt.run_generation,
        accepted_at=receipt.accepted_at,
        completed_at=receipt.completed_at,
        receipt_sequence=receipt.receipt_sequence,
    )


def _digest(value: dict[str, object]) -> str:
    encoded = json.dumps(value, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(encoded.encode()).hexdigest()
