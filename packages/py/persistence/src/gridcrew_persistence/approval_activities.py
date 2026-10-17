"""Durable approval-round facts used only from the Temporal child Workflow."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Literal, cast
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from gridcrew_application import (
    Action,
    AuthenticationMethod,
    AuthorizationRequest,
    AuthorizationService,
    ResourceAttributes,
    ResourceScope,
)
from gridcrew_application.platform import PlatformApplicationError
from gridcrew_contracts import (
    ApprovalCommandMessage,
    ApprovalWorkflowInput,
    ApprovalWorkflowOutcome,
    CommandProcessingResult,
    SubmitApprovalDecisionRequest,
    approval_subject_digest,
)
from gridcrew_contracts.task_agent_approval_round import (
    HumanApprovalInput,
    TaskAgentApprovalWorkflowInput,
)
from gridcrew_domain import ActorType
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from gridcrew_persistence.authorization import SqlAuthorizationReader, SqlSecurityAuditWriter
from gridcrew_persistence.command_lock import lock_approval, lock_command
from gridcrew_persistence.models import (
    Approval,
    ApprovalDecision,
    ApprovalRound,
    AuditEvent,
    CommandReceipt,
    DigitalEmployee,
    EmployeeRelease,
    InputRevision,
    OutboxEvent,
    Principal,
    Task,
    TaskCommand,
    WorkflowExecutionChain,
)
from gridcrew_persistence.task_agent_approval_rounds import SqlTaskAgentApprovalSubjects

_TIMEOUT_NAMESPACE = uuid5(NAMESPACE_URL, "gridcrew/m2/approval-timeout/v1")


class SqlApprovalActivityStore:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        authorization: AuthorizationService,
        agent_subjects: SqlTaskAgentApprovalSubjects | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._authorization = authorization
        self._agent_subjects = agent_subjects

    @classmethod
    def from_engine(
        cls, engine: AsyncEngine, agent_subjects: SqlTaskAgentApprovalSubjects | None = None
    ) -> SqlApprovalActivityStore:
        return cls(
            async_sessionmaker(engine, expire_on_commit=False),
            AuthorizationService(
                SqlAuthorizationReader.from_engine(engine),
                SqlSecurityAuditWriter.from_engine(engine),
            ),
            agent_subjects,
        )

    async def begin(
        self,
        request: HumanApprovalInput,
        *,
        workflow_id: str,
        run_id: str,
    ) -> HumanApprovalInput:
        async with self._session_factory() as session, session.begin():
            task = await _task(
                session,
                request.tenant_id,
                request.task_id,
                lock=isinstance(request, TaskAgentApprovalWorkflowInput),
            )
            if isinstance(request, TaskAgentApprovalWorkflowInput):
                if self._agent_subjects is None:
                    raise ValueError("Agent approval subject consumer is unavailable")
                await self._agent_subjects.read(
                    session, task, request, workflow_id=workflow_id, run_id=run_id, phase="begin"
                )
            else:
                _validate_request(task, request)
                await _validate_subject(session, task, request)
            await _require_parent_chain(session, task, workflow_id)
            await lock_approval(session, request.tenant_id, request.approval_id)
            _, assignment = await self._authorization.authorize_with_snapshot(
                principal_id=request.approver_principal_id,
                actor_type=ActorType.HUMAN,
                authentication_method=AuthenticationMethod.TRUSTED_SYSTEM,
                tenant_id=request.tenant_id,
                request=AuthorizationRequest(
                    action=Action.APPROVAL_DECIDE.value,
                    resource_type="approval",
                    resource_id=request.approval_id,
                    scope=ResourceScope(
                        request.tenant_id,
                        organization_id=task.organization_id,
                        workspace_id=task.workspace_id,
                    ),
                ),
                resource=ResourceAttributes(),
                source_fingerprint="internal:approval-assignment",
                correlation_id=request.correlation_id,
                trace_id=request.trace_id,
            )
            if not assignment.allowed:
                raise ValueError("assigned approver has no current approval permission")
            approval = await session.scalar(
                select(Approval).where(
                    Approval.tenant_id == request.tenant_id, Approval.id == request.approval_id
                )
            )
            approval_type = (
                "agent_plan"
                if isinstance(request, TaskAgentApprovalWorkflowInput)
                else "deliver_result"
            )
            if approval is None:
                approval = Approval(
                    id=request.approval_id,
                    tenant_id=request.tenant_id,
                    task_id=request.task_id,
                    approval_type=approval_type,
                )
                session.add(approval)
                await session.flush()
            elif approval.task_id != request.task_id or approval.approval_type != approval_type:
                raise ValueError("approval identity was reused for another task")
            round_record = await session.scalar(
                select(ApprovalRound)
                .where(
                    ApprovalRound.tenant_id == request.tenant_id,
                    ApprovalRound.approval_id == request.approval_id,
                    ApprovalRound.round == request.round,
                )
                .with_for_update()
            )
            created_round = round_record is None
            if round_record is None:
                session.add(
                    ApprovalRound(
                        tenant_id=request.tenant_id,
                        approval_id=request.approval_id,
                        round=request.round,
                        target_action=request.target_action,
                        subject_digest=request.subject_digest,
                        input_revision_id=request.input_revision_id,
                        artifact_id=None,
                        artifact_version=None,
                        risk_level=request.risk_level,
                        approver_principal_id=request.approver_principal_id,
                        escalation_principal_id=request.escalation_principal_id,
                        deadline_at=request.deadline_at,
                        child_workflow_id=workflow_id,
                        child_run_id=run_id,
                        status_view="pending",
                    )
                )
            elif (
                round_record.subject_digest != request.subject_digest
                or round_record.target_action != request.target_action
                or round_record.approver_principal_id != request.approver_principal_id
                or round_record.escalation_principal_id != request.escalation_principal_id
                or round_record.child_workflow_id != workflow_id
                or round_record.child_run_id != run_id
                or round_record.deadline_at != request.deadline_at
                or round_record.input_revision_id != request.input_revision_id
                or round_record.risk_level != request.risk_level
            ):
                raise ValueError("approval round does not match its Temporal child")
            if isinstance(request, TaskAgentApprovalWorkflowInput):
                assert self._agent_subjects is not None
                if created_round:
                    await _audit_agent_round(
                        session, task, request, workflow_id, run_id, assignment.policy_versions
                    )
                await self._agent_subjects.revalidate(session, task, request, "begin")
            await session.flush()
        return request

    async def decide(
        self,
        message: ApprovalCommandMessage,
        *,
        workflow_id: str,
        run_id: str,
    ) -> CommandProcessingResult:
        command = await self._command(message)
        snapshot, decision = await self._authorization.authorize_with_snapshot(
            principal_id=command.actor_id,
            actor_type=ActorType.HUMAN,
            authentication_method=AuthenticationMethod.TRUSTED_SYSTEM,
            tenant_id=message.tenant_id,
            request=AuthorizationRequest(
                action=Action.APPROVAL_DECIDE.value,
                resource_type="approval",
                resource_id=message.approval_id,
                scope=ResourceScope(
                    message.tenant_id,
                    organization_id=command.organization_id,
                    workspace_id=command.workspace_id,
                ),
            ),
            resource=ResourceAttributes(),
            source_fingerprint="internal:approval-activity",
            correlation_id=command.correlation_id,
            trace_id=command.trace_id,
        )
        async with self._session_factory() as session, session.begin():
            await lock_command(session, message.tenant_id, message.command_id)
            persisted_command = await session.scalar(
                select(TaskCommand).where(
                    TaskCommand.tenant_id == message.tenant_id,
                    TaskCommand.command_id == message.command_id,
                )
            )
            if persisted_command is None:
                raise ValueError("approval command disappeared")
            command = persisted_command
            existing = await _terminal_receipt(session, command)
            if existing is not None:
                return existing
            task, approval, round_record = await _round(
                session, message.tenant_id, message.approval_id, message.round
            )
            if (
                task.id != message.task_id
                or command.task_id != task.id
                or command.command_type != "approval_decide"
                or command.target_approval_round != message.round
                or command.actor_id != round_record.approver_principal_id
                or command.actor_id == task.requester_principal_id
                or command.organization_id != task.organization_id
                or command.workspace_id != task.workspace_id
                or round_record.child_workflow_id != workflow_id
                or round_record.child_run_id != run_id
                or command.payload.get("approval_id") != str(approval.id)
                or command.payload.get("subject_digest") != round_record.subject_digest
            ):
                return await _reject(session, command, "approval_target_changed", run_id)
            if round_record.status_view != "pending":
                return await _reject(session, command, "approval_round_closed", run_id)
            if approval.approval_type not in {"deliver_result", "agent_plan"}:
                return await _reject(session, command, "approval_subject_unavailable", run_id)
            if round_record.deadline_at <= datetime.now(UTC):
                return await _reject(session, command, "approval_round_expired", run_id)
            if snapshot is None or not decision.allowed:
                return await _reject(session, command, "authorization_revoked", run_id)
            principal = await session.scalar(
                select(Principal)
                .where(Principal.id == command.actor_id, Principal.status == "active")
                .with_for_update()
            )
            if principal is None or principal.actor_type != "human":
                return await _reject(session, command, "approver_inactive", run_id)
            try:
                payload = SubmitApprovalDecisionRequest.model_validate(
                    {
                        "command_id": message.command_id,
                        "decision": command.payload.get("decision"),
                        "conditions": command.payload.get("conditions") or None,
                        "reason": command.payload.get("reason"),
                    }
                )
            except ValueError:
                return await _reject(session, command, "approval_payload_invalid", run_id)
            winner = await session.scalar(
                select(ApprovalDecision.id).where(
                    ApprovalDecision.tenant_id == message.tenant_id,
                    ApprovalDecision.approval_id == message.approval_id,
                    ApprovalDecision.round == message.round,
                )
            )
            if winner is not None:
                return await _reject(session, command, "approval_round_closed", run_id)
            agent_request = None
            if approval.approval_type == "agent_plan":
                if self._agent_subjects is None:
                    return await _reject(session, command, "approval_subject_unavailable", run_id)
                try:
                    agent_request = await self._agent_subjects.for_round(
                        session,
                        task,
                        round_record,
                        workflow_id=workflow_id,
                        run_id=run_id,
                        phase="decide",
                    )
                except (ValueError, PlatformApplicationError):
                    return await _reject(session, command, "approval_subject_changed", run_id)
            now = datetime.now(UTC)
            outcome = ApprovalWorkflowOutcome(
                approval_id=approval.id,
                round=message.round,
                subject_digest=round_record.subject_digest,
                decision=payload.decision,
                command_id=message.command_id,
                decided_by=command.actor_id,
                conditions=payload.conditions,
                decided_at=now,
            )
            session.add(
                ApprovalDecision(
                    id=uuid4(),
                    tenant_id=message.tenant_id,
                    approval_id=approval.id,
                    round=message.round,
                    command_id=message.command_id,
                    decision=payload.decision,
                    conditions=payload.conditions.model_dump(exclude_none=True)
                    if payload.conditions
                    else {},
                    decided_by=command.actor_id,
                    authorization_result={
                        "allowed": True,
                        "membership_id": str(snapshot.context.membership_id),
                        "checked_at": now.isoformat(),
                        "subject_digest": round_record.subject_digest,
                    },
                    policy_versions=list(decision.policy_versions),
                    decided_at=now,
                )
            )
            round_record.status_view = payload.decision
            await _append_receipt(
                session,
                command,
                phase="accepted",
                result_code=None,
                run_id=run_id,
                summary={"round": message.round},
            )
            await _append_receipt(
                session,
                command,
                phase="completed",
                result_code=payload.decision,
                run_id=run_id,
                summary={"round": message.round, "decision": payload.decision},
            )
            await _audit_decision(
                session,
                task,
                command,
                outcome,
                decision.policy_versions,
                actor_type="human",
                reason=payload.reason,
            )
            if agent_request is not None:
                assert self._agent_subjects is not None
                await self._agent_subjects.revalidate(session, task, agent_request, "decide")
            await session.flush()
            return CommandProcessingResult(
                command_id=message.command_id,
                phase="completed",
                result_code=payload.decision,
                result_summary={"round": message.round, "decision": payload.decision},
                approval_outcome=outcome,
            )

    async def timeout(
        self,
        request: HumanApprovalInput,
        *,
        workflow_id: str,
        run_id: str,
    ) -> ApprovalWorkflowOutcome:
        async with self._session_factory() as session, session.begin():
            task, approval, round_record = await _round(
                session, request.tenant_id, request.approval_id, request.round
            )
            if (
                task.id != request.task_id
                or round_record.child_workflow_id != workflow_id
                or round_record.child_run_id != run_id
                or round_record.subject_digest != request.subject_digest
                or approval.approval_type
                != (
                    "agent_plan"
                    if isinstance(request, TaskAgentApprovalWorkflowInput)
                    else "deliver_result"
                )
            ):
                raise ValueError("approval timer targets another Temporal child")
            if isinstance(request, TaskAgentApprovalWorkflowInput):
                if self._agent_subjects is None:
                    raise ValueError("Agent approval subject consumer is unavailable")
                await self._agent_subjects.read(
                    session, task, request, workflow_id=workflow_id, run_id=run_id, phase="timeout"
                )
            winner = await session.scalar(
                select(ApprovalDecision).where(
                    ApprovalDecision.tenant_id == request.tenant_id,
                    ApprovalDecision.approval_id == request.approval_id,
                    ApprovalDecision.round == request.round,
                )
            )
            if winner is not None:
                return _outcome_from_decision(round_record, winner)
            employee_principal_id = await session.scalar(
                select(DigitalEmployee.principal_id)
                .join(
                    EmployeeRelease,
                    (EmployeeRelease.tenant_id == DigitalEmployee.tenant_id)
                    & (EmployeeRelease.digital_employee_id == DigitalEmployee.id),
                )
                .where(
                    EmployeeRelease.tenant_id == request.tenant_id,
                    EmployeeRelease.id == task.employee_release_id,
                )
            )
            if employee_principal_id is None:
                raise ValueError("approval timer has no task employee principal")
            now = datetime.now(UTC)
            command_id = uuid5(
                _TIMEOUT_NAMESPACE,
                f"{request.tenant_id}:{request.approval_id}:{request.round}",
            )
            payload: dict[str, object] = {
                "schema_version": 1,
                "source": "temporal_timer",
                "approval_id": str(request.approval_id),
                "round": request.round,
                "subject_digest": request.subject_digest,
            }
            timeout_command = TaskCommand(
                tenant_id=request.tenant_id,
                command_id=command_id,
                schema_version=1,
                task_id=task.id,
                command_type="approval_timeout",
                target_input_round=None,
                target_approval_round=request.round,
                expected_task_version=task.version,
                actor_id=employee_principal_id,
                organization_id=task.organization_id,
                workspace_id=task.workspace_id,
                payload=payload,
                payload_hash=_digest(payload),
                correlation_id=request.correlation_id,
                trace_id=request.trace_id,
                expires_at=request.deadline_at,
            )
            session.add(timeout_command)
            await session.flush()
            outcome = ApprovalWorkflowOutcome(
                approval_id=request.approval_id,
                round=request.round,
                subject_digest=request.subject_digest,
                decision="timed_out",
                command_id=command_id,
                decided_by=employee_principal_id,
                conditions=None,
                decided_at=now,
            )
            session.add(
                ApprovalDecision(
                    id=uuid4(),
                    tenant_id=request.tenant_id,
                    approval_id=request.approval_id,
                    round=request.round,
                    command_id=command_id,
                    decision="timed_out",
                    conditions={},
                    decided_by=employee_principal_id,
                    authorization_result={"source": "temporal_timer", "allowed": False},
                    policy_versions=["m2:approval-timeout-v1"],
                    decided_at=now,
                )
            )
            round_record.status_view = "timed_out"
            await _append_receipt(
                session,
                timeout_command,
                phase="completed",
                result_code="timed_out",
                run_id=run_id,
                summary={"round": request.round, "decision": "timed_out"},
            )
            await _audit_decision(
                session,
                task,
                timeout_command,
                outcome,
                ("m2:approval-timeout-v1",),
                actor_type="digital_employee",
                reason="Temporal approval deadline elapsed",
            )
            if isinstance(request, TaskAgentApprovalWorkflowInput):
                assert self._agent_subjects is not None
                await self._agent_subjects.revalidate(session, task, request, "timeout")
            await session.flush()
            return outcome

    async def _command(self, message: ApprovalCommandMessage) -> TaskCommand:
        async with self._session_factory() as session:
            command = await session.scalar(
                select(TaskCommand).where(
                    TaskCommand.tenant_id == message.tenant_id,
                    TaskCommand.command_id == message.command_id,
                )
            )
            if command is None:
                raise ValueError("approval command is not persisted")
            return command


async def _task(
    session: AsyncSession, tenant_id: UUID, task_id: UUID, *, lock: bool = False
) -> Task:
    query = select(Task).where(Task.tenant_id == tenant_id, Task.id == task_id)
    if lock:
        query = query.with_for_update()
    task = await session.scalar(query)
    if task is None:
        raise ValueError("approval Task is not present")
    return task


def _validate_request(task: Task, request: ApprovalWorkflowInput) -> None:
    manifest = task.input_manifest
    if (
        manifest.get("require_approval") is not True
        or task.risk_level != request.risk_level
        or request.target_action != "task:deliver_result"
        or request.approver_principal_id == task.requester_principal_id
    ):
        raise ValueError("approval request conflicts with frozen Task facts")
    named_approver = manifest.get("approver_principal_id")
    escalation = manifest.get("escalation_principal_id")
    if request.round == 1 and named_approver != str(request.approver_principal_id):
        raise ValueError("first approval round has an unassigned approver")
    if request.round > 1 and str(request.approver_principal_id) not in {
        named_approver,
        escalation,
    }:
        raise ValueError("later approval round has an unassigned approver")


async def _validate_subject(
    session: AsyncSession, task: Task, request: ApprovalWorkflowInput
) -> None:
    artifact = task.input_manifest.get("artifact")
    if (
        not isinstance(artifact, dict)
        or artifact.get("expected_checksum") != request.source_checksum
    ):
        raise ValueError("approval source checksum differs from the frozen Task input")
    if request.input_revision_id is None:
        if request.input_digest != task.input_digest:
            raise ValueError("approval input digest differs from the frozen Task input")
    else:
        revision = await session.scalar(
            select(InputRevision).where(
                InputRevision.tenant_id == request.tenant_id,
                InputRevision.id == request.input_revision_id,
                InputRevision.task_id == request.task_id,
            )
        )
        if revision is None or revision.input_digest != request.input_digest:
            raise ValueError("approval input revision is not an authorized Task revision")
        latest = await session.scalar(
            select(InputRevision.id)
            .where(
                InputRevision.tenant_id == request.tenant_id,
                InputRevision.task_id == request.task_id,
            )
            .order_by(InputRevision.round.desc(), InputRevision.revision.desc())
            .limit(1)
        )
        if latest != request.input_revision_id:
            raise ValueError("approval input revision is stale")
    if request.subject_digest != approval_subject_digest(
        tenant_id=request.tenant_id,
        task_id=request.task_id,
        round=request.round,
        input_digest=request.input_digest,
        input_revision_id=request.input_revision_id,
        source_checksum=request.source_checksum,
        output_checksum=request.output_checksum,
        output_size_bytes=request.output_size_bytes,
    ):
        raise ValueError("approval subject digest is invalid")


async def _require_parent_chain(session: AsyncSession, task: Task, child_workflow_id: str) -> None:
    chain = await session.scalar(
        select(WorkflowExecutionChain).where(
            WorkflowExecutionChain.tenant_id == task.tenant_id,
            WorkflowExecutionChain.task_id == task.id,
        )
    )
    if chain is None or child_workflow_id == chain.workflow_id:
        raise ValueError("approval child has no acknowledged parent Task")


async def _round(
    session: AsyncSession, tenant_id: UUID, approval_id: UUID, round: int
) -> tuple[Task, Approval, ApprovalRound]:
    approval = await session.scalar(
        select(Approval).where(Approval.tenant_id == tenant_id, Approval.id == approval_id)
    )
    if approval is None:
        raise ValueError("approval is not present")
    task = await _task(session, tenant_id, approval.task_id)
    round_record = await session.scalar(
        select(ApprovalRound)
        .where(
            ApprovalRound.tenant_id == tenant_id,
            ApprovalRound.approval_id == approval_id,
            ApprovalRound.round == round,
        )
        .with_for_update()
    )
    if round_record is None:
        raise ValueError("approval round is not present")
    return task, approval, round_record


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
    outcome = None
    if receipt.phase == "completed" and command.command_type == "approval_decide":
        decision = await session.scalar(
            select(ApprovalDecision).where(
                ApprovalDecision.tenant_id == command.tenant_id,
                ApprovalDecision.command_id == command.command_id,
            )
        )
        round_record = await session.scalar(
            select(ApprovalRound).where(
                ApprovalRound.tenant_id == command.tenant_id,
                ApprovalRound.approval_id == UUID(str(command.payload["approval_id"])),
                ApprovalRound.round == command.target_approval_round,
            )
        )
        if decision is None or round_record is None:
            raise ValueError("completed approval command has no decision fact")
        outcome = _outcome_from_decision(round_record, decision)
    return CommandProcessingResult(
        command_id=command.command_id,
        phase=cast(Literal["completed", "rejected"], receipt.phase),
        result_code=receipt.result_code or "unknown",
        result_summary=receipt.result_summary,
        approval_outcome=outcome,
    )


async def _reject(
    session: AsyncSession, command: TaskCommand, code: str, run_id: str
) -> CommandProcessingResult:
    await _append_receipt(
        session,
        command,
        phase="rejected",
        result_code=code,
        run_id=run_id,
        summary={"reason": code},
    )
    return CommandProcessingResult(
        command_id=command.command_id,
        phase="rejected",
        result_code=code,
        result_summary={"reason": code},
    )


async def _append_receipt(
    session: AsyncSession,
    command: TaskCommand,
    *,
    phase: str,
    result_code: str | None,
    run_id: str,
    summary: dict[str, object],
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
        select(WorkflowExecutionChain.current_generation).where(
            WorkflowExecutionChain.tenant_id == command.tenant_id,
            WorkflowExecutionChain.task_id == command.task_id,
        )
    )
    if generation is None:
        raise ValueError("approval receipt has no acknowledged parent Run generation")
    now = datetime.now(UTC)
    session.add(
        CommandReceipt(
            tenant_id=command.tenant_id,
            command_id=command.command_id,
            receipt_sequence=sequence,
            phase=phase,
            result_code=result_code,
            result_summary=summary,
            run_id=run_id,
            run_generation=generation,
            accepted_at=now if phase in {"accepted", "processing", "completed"} else None,
            completed_at=now if phase in {"completed", "rejected"} else None,
            source_event_id=f"approval:{command.command_id}:{phase}:{sequence}",
        )
    )
    await session.flush()


def _outcome_from_decision(
    round_record: ApprovalRound, decision: ApprovalDecision
) -> ApprovalWorkflowOutcome:
    return ApprovalWorkflowOutcome.model_validate(
        {
            "approval_id": round_record.approval_id,
            "round": round_record.round,
            "subject_digest": round_record.subject_digest,
            "decision": decision.decision,
            "command_id": decision.command_id,
            "decided_by": decision.decided_by,
            "conditions": decision.conditions or None,
            "decided_at": decision.decided_at,
        }
    )


async def _audit_decision(
    session: AsyncSession,
    task: Task,
    command: TaskCommand,
    outcome: ApprovalWorkflowOutcome,
    policy_versions: tuple[str, ...],
    *,
    actor_type: str,
    reason: str,
) -> None:
    summary: dict[str, object] = {
        "approval_id": str(outcome.approval_id),
        "round": outcome.round,
        "decision": outcome.decision,
        "subject_digest": outcome.subject_digest,
    }
    session.add_all(
        [
            AuditEvent(
                id=uuid4(),
                tenant_id=task.tenant_id,
                organization_id=task.organization_id,
                workspace_id=task.workspace_id,
                actor_id=command.actor_id,
                actor_type=actor_type,
                action="approval:decide",
                object_type="approval",
                object_id=outcome.approval_id,
                before_summary=None,
                after_summary=summary,
                reason=reason,
                result="success",
                policy_versions=list(policy_versions),
                schema_version=1,
                correlation_id=command.correlation_id,
                trace_id=command.trace_id,
                occurred_at=outcome.decided_at,
            ),
            OutboxEvent(
                event_id=uuid4(),
                event_type="gridcrew.approval.decision.v1",
                schema_version=1,
                tenant_id=task.tenant_id,
                organization_id=task.organization_id,
                workspace_id=task.workspace_id,
                actor_id=command.actor_id,
                actor_type=actor_type,
                occurred_at=outcome.decided_at,
                producer="gridcrew-worker-tool",
                correlation_id=command.correlation_id,
                causation_id=None,
                trace_id=command.trace_id,
                idempotency_key=f"approval-decision:{command.command_id}",
                aggregate_type="approval",
                aggregate_id=outcome.approval_id,
                aggregate_version=outcome.round,
                payload={"aggregate_id": str(outcome.approval_id), "result": summary},
                status="pending",
                attempt_count=0,
                available_at=outcome.decided_at,
            ),
        ]
    )


async def _audit_agent_round(
    session: AsyncSession,
    task: Task,
    request: TaskAgentApprovalWorkflowInput,
    workflow_id: str,
    run_id: str,
    policy_versions: tuple[str, ...],
) -> None:
    principal = await session.get(Principal, request.execution_principal_id)
    if (
        principal is None
        or principal.status != "active"
        or principal.actor_type not in {"service", "digital_employee"}
    ):
        raise ValueError("Agent approval round initiator is unavailable")
    now = datetime.now(UTC)
    summary = {
        "task_id": str(task.id),
        "approval_id": str(request.approval_id),
        "round": request.round,
        "subject_digest": request.subject_digest,
        "preparation_operation_id": str(request.preparation.operation_id),
        "document_checksum": request.preparation.document_checksum,
        "input_digest": request.input_digest,
        "risk_level": request.risk_level,
        "child_workflow_id": workflow_id,
        "child_run_id": run_id,
        "parent_run_id": request.parent.run_id,
        "run_generation": request.parent.run_generation,
    }
    session.add_all(
        [
            AuditEvent(
                id=uuid4(),
                tenant_id=task.tenant_id,
                organization_id=task.organization_id,
                workspace_id=task.workspace_id,
                actor_id=principal.id,
                actor_type=principal.actor_type,
                action="approval:round_opened",
                object_type="approval",
                object_id=request.approval_id,
                before_summary=None,
                after_summary=summary,
                reason="Prepared Agent subject admitted by its native child",
                result="success",
                policy_versions=list(policy_versions),
                schema_version=1,
                correlation_id=request.correlation_id,
                trace_id=request.trace_id,
                occurred_at=now,
            ),
            OutboxEvent(
                event_id=uuid4(),
                event_type="gridcrew.approval.round_opened.v1",
                schema_version=1,
                tenant_id=task.tenant_id,
                organization_id=task.organization_id,
                workspace_id=task.workspace_id,
                actor_id=principal.id,
                actor_type=principal.actor_type,
                occurred_at=now,
                producer="gridcrew-worker-tool",
                correlation_id=request.correlation_id,
                causation_id=None,
                trace_id=request.trace_id,
                idempotency_key=f"agent-approval-round:{request.approval_id}:{request.round}",
                aggregate_type="approval",
                aggregate_id=request.approval_id,
                aggregate_version=request.round,
                payload={"aggregate_id": str(request.approval_id), "result": summary},
                status="pending",
                attempt_count=0,
                available_at=now,
            ),
        ]
    )


def _digest(value: dict[str, object]) -> str:
    encoded = json.dumps(value, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(encoded.encode()).hexdigest()
