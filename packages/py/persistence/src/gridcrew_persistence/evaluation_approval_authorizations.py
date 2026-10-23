"""Complete bounded SQL approval inventory, with independently authorized private reads."""

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, cast
from uuid import UUID

from gridcrew_application import (
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSubject,
    InvalidMutation,
    ResourceAttributes,
    ResourceScope,
)
from gridcrew_application.artifacts import ArtifactService
from gridcrew_application.authorization_capture import authorization_evaluator_checksum
from gridcrew_application.evaluation_approval_authorizations import (
    approval_native_source_checksum,
    parent_references_approval,
)
from gridcrew_application.historical_approval_authorization import (
    original_approval_authorization_verifier_checksum,
    original_approval_decision_authorization_violations,
)
from gridcrew_application.model_call_queries import TaskReadAuthority
from gridcrew_contracts.approval_authorizations import (
    APPROVAL_AUTHORIZATION_KIND,
    ApprovalDecisionAuthorizationBinding,
    ApprovalDecisionAuthorizationDocument,
    ApprovalDecisionAuthorizationEnvelope,
    CapturedApprovalCommand,
    approval_authorization_checksum,
    approval_authorization_identity,
    approval_authorization_key,
)
from gridcrew_contracts.evaluation_approval_authorizations import (
    HistoricalApprovalAuthorization,
    HistoricalApprovalAuthorizationSources,
    HistoricalApprovalCommand,
    HistoricalApprovalReceipt,
    HistoricalApprovalRound,
)
from gridcrew_contracts.evaluation_native import EvaluationCaseNativeSources
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.task_agent_inputs import TaskAgentInputManifest
from gridcrew_contracts.task_commands import (
    ApprovalCommandMessage,
    CommandPhase,
    SubmitApprovalDecisionRequest,
)
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.approval_facts import (
    _outcome_from_decision,
    approval_timeout_command_id,
)
from gridcrew_persistence.model_observation_documents import ModelSourceBlobs, evidence_stamp
from gridcrew_persistence.models import (
    Approval,
    ApprovalDecision,
    ApprovalRound,
    CommandReceipt,
    Evidence,
    Task,
    TaskCommand,
)
from gridcrew_persistence.selected_permissions import require_current_actions


def _body(row: Any) -> dict[str, Any]:
    # Convert now: ORM identity-map objects may be refreshed during later I/O.
    value = json.loads(
        json.dumps(
            {column.name: getattr(row, column.name) for column in row.__table__.columns},
            default=str,
            sort_keys=True,
        )
    )
    assert isinstance(value, dict)
    return value


@dataclass(frozen=True)
class _Inventory:
    task: Task
    approvals: tuple[Approval, ...]
    rounds: tuple[ApprovalRound, ...]
    decisions: tuple[ApprovalDecision, ...]
    commands: tuple[TaskCommand, ...]
    receipts: tuple[CommandReceipt, ...]
    evidence: tuple[Evidence, ...]
    checksum: str


async def _inventory(session: AsyncSession, tenant: UUID, identity: UUID) -> _Inventory:
    task = await session.scalar(
        select(Task)
        .where(Task.tenant_id == tenant, Task.id == identity)
        .execution_options(populate_existing=True)
    )
    if task is None:
        raise InvalidMutation("Historical approval Task is unavailable")

    async def take(model: Any, limit: int, *conditions: Any) -> tuple[Any, ...]:
        values = tuple(
            await session.scalars(
                select(model)
                .where(model.tenant_id == tenant, *conditions)
                .limit(limit + 1)
                .execution_options(populate_existing=True)
            )
        )
        if len(values) > limit:
            raise InvalidMutation("Historical approval inventory exceeds its bound")
        return tuple(sorted(values, key=lambda r: json.dumps(_body(r), sort_keys=True)))

    approvals = await take(Approval, 64, Approval.task_id == identity)
    approval_ids = tuple(a.id for a in approvals)
    rounds = await take(ApprovalRound, 128, ApprovalRound.approval_id.in_(approval_ids))
    decisions = await take(ApprovalDecision, 128, ApprovalDecision.approval_id.in_(approval_ids))
    commands = await take(
        TaskCommand,
        256,
        TaskCommand.task_id == identity,
        TaskCommand.command_type.in_(("approval_decide", "approval_timeout")),
    )
    ids = tuple(c.command_id for c in commands)
    receipts = await take(CommandReceipt, 2048, CommandReceipt.command_id.in_(ids))
    expected = tuple(approval_authorization_identity(c) for c in ids)
    evidence = await take(
        Evidence,
        256,
        or_(
            (Evidence.source_kind == APPROVAL_AUTHORIZATION_KIND)
            & (Evidence.verification_details["task_id"].as_string() == str(identity)),
            Evidence.id.in_(expected),
        ),
    )
    if any(e.id not in expected for e in evidence):
        raise InvalidMutation("Approval authorization has no original command")
    stamp = payload_checksum(
        {
            "task": _body(task),
            **{
                name: [_body(r) for r in rows]
                for name, rows in (
                    ("approvals", approvals),
                    ("rounds", rounds),
                    ("decisions", decisions),
                    ("commands", commands),
                    ("receipts", receipts),
                    ("evidence", evidence),
                )
            },
        }
    )
    return _Inventory(task, approvals, rounds, decisions, commands, receipts, evidence, stamp)


def _command(row: TaskCommand) -> CapturedApprovalCommand:
    return CapturedApprovalCommand.model_validate(
        {name: getattr(row, name) for name in CapturedApprovalCommand.model_fields}
    )


class SqlEvaluationApprovalAuthorizations:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        authorization: AuthorizationService,
        tasks: TaskReadAuthority,
        artifacts: ArtifactService,
        blobs: ModelSourceBlobs,
        *,
        environment: str,
    ) -> None:
        if environment not in {"local", "test", "development", "staging", "production"}:
            raise ValueError("Explicit approval history storage environment is required")
        self._sessions, self._authorization, self._tasks, self._artifacts, self._blobs = (
            sessions,
            authorization,
            tasks,
            artifacts,
            blobs,
        )
        self._environment = environment

    async def read(
        self, subject: AuthorizationSubject, source: EvaluationCaseNativeSources
    ) -> HistoricalApprovalAuthorizationSources:
        source = EvaluationCaseNativeSources.model_validate(source.model_dump())
        if any(
            r.target.tenant_id != subject.tenant_id or r.target.task_id != source.task_id
            for r in source.runs
        ):
            raise InvalidMutation("Approval history belongs to another native Task")
        task = await self._tasks.get_task(subject, source.task_id)
        async with self._sessions() as session:
            original = await _inventory(session, subject.tenant_id, source.task_id)
        native_scope = source.runs[0].target
        if (task.tenant_id, task.id, task.organization_id, task.workspace_id) != (
            subject.tenant_id,
            source.task_id,
            native_scope.organization_id,
            native_scope.workspace_id,
        ):
            raise InvalidMutation("Approval history scope differs from the original case")
        original_task = task

        async def current() -> None:
            latest = await self._tasks.get_task(subject, source.task_id)
            if latest != original_task:
                raise InvalidMutation("Approval Task changed during historical reads")
            scope = ResourceScope(subject.tenant_id, task.organization_id, task.workspace_id)
            attrs = ResourceAttributes(
                task.owner_principal_id, task.execution.state if task.execution else "pending"
            )
            await require_current_actions(
                self._authorization,
                subject,
                (
                    (AuthorizationRequest("task:read", "task", task.id, scope), attrs),
                    (
                        AuthorizationRequest(
                            "execution:read", "workflow_execution", task.id, scope
                        ),
                        attrs,
                    ),
                    *(
                        (AuthorizationRequest("approval:read", "approval", a.id, scope), attrs)
                        for a in original.approvals
                    ),
                    *(
                        (
                            AuthorizationRequest(
                                "evidence:read",
                                "evidence",
                                evidence.id,
                                ResourceScope(
                                    evidence.tenant_id,
                                    evidence.organization_id,
                                    evidence.workspace_id,
                                ),
                            ),
                            ResourceAttributes(status="active"),
                        )
                        for evidence in original.evidence
                    ),
                ),
            )

        await current()
        approvals = {a.id: a for a in original.approvals}
        rounds = {(r.approval_id, r.round): r for r in original.rounds}
        commands = {c.command_id: c for c in original.commands}
        if len(rounds) != len(original.rounds) or len(commands) != len(original.commands):
            raise InvalidMutation("Approval inventory has duplicate identities")
        decisions = {(d.approval_id, d.round): d for d in original.decisions}
        if len(decisions) != len(original.decisions) or any(k not in rounds for k in decisions):
            raise InvalidMutation("Approval decision has no unique original round")
        sidecars = {e.id: e for e in original.evidence}
        command_items = []
        for command in original.commands:
            try:
                approval_id = UUID(str(command.payload.get("approval_id")))
            except ValueError:
                raise InvalidMutation("Approval command target is malformed") from None
            key = approval_id, command.target_approval_round
            if key not in rounds or (command.organization_id, command.workspace_id) != (
                task.organization_id,
                task.workspace_id,
            ):
                raise InvalidMutation("Approval command lacks its original scoped round")
            row = rounds[key]
            receipts = sorted(
                (r for r in original.receipts if r.command_id == command.command_id),
                key=lambda r: r.receipt_sequence,
            )
            if not receipts or [r.receipt_sequence for r in receipts] != list(
                range(1, len(receipts) + 1)
            ):
                raise InvalidMutation("Approval command receipt sequence is incomplete")
            winner = decisions.get(key)
            expected = sidecars.get(approval_authorization_identity(command.command_id))
            authorization = None
            if (
                winner is not None
                and winner.command_id == command.command_id
                and winner.authorization_result.get("original_authorization") is not None
                and expected is None
            ):
                raise InvalidMutation("Approval decision lost its original authorization evidence")
            if expected is not None:
                if (
                    winner is None
                    or winner.command_id != command.command_id
                    or command.command_type != "approval_decide"
                ):
                    raise InvalidMutation("Approval authorization has no accepted human decision")
                authorization = await self._read_authorization(
                    subject,
                    original.task,
                    approvals[approval_id],
                    row,
                    command,
                    winner,
                    expected,
                    current,
                )
            if winner is not None and winner.command_id == command.command_id:
                if not any(
                    r.phase == "completed"
                    and r.result_code == winner.decision
                    and r.run_id == row.child_run_id
                    for r in receipts
                ):
                    raise InvalidMutation("Approval winner lacks its original completed receipt")
                if command.command_type == "approval_timeout":
                    payload = {
                        "schema_version": 1,
                        "source": "temporal_timer",
                        "approval_id": str(row.approval_id),
                        "round": row.round,
                        "subject_digest": row.subject_digest,
                    }
                    if (
                        winner.decision != "timed_out"
                        or winner.authorization_result.get("source") != "temporal_timer"
                        or winner.decided_by != command.actor_id
                        or command.command_id
                        != approval_timeout_command_id(
                            command.tenant_id, row.approval_id, row.round
                        )
                        or command.payload != payload
                        or command.payload_hash != payload_checksum(payload)
                        or bool(winner.conditions)
                    ):
                        raise InvalidMutation("Approval timer has a fabricated human outcome")
                elif (
                    winner.decision == "timed_out"
                    or winner.decided_by != command.actor_id
                    or command.actor_id != row.approver_principal_id
                ):
                    raise InvalidMutation("Approval human outcome differs from its command")
                else:
                    payload_request = SubmitApprovalDecisionRequest.model_validate(
                        {
                            "command_id": command.command_id,
                            "decision": command.payload.get("decision"),
                            "conditions": command.payload.get("conditions") or None,
                            "reason": command.payload.get("reason"),
                        }
                    )
                    if (
                        command.payload.get("subject_digest") != row.subject_digest
                        or payload_request.decision != winner.decision
                        or payload_request.conditions
                        != _outcome_from_decision(row, winner).conditions
                    ):
                        raise InvalidMutation("Approval human payload differs from its outcome")
            elif any(r.phase == "completed" for r in receipts):
                raise InvalidMutation("Completed approval command has no original decision")
            command_items.append(
                HistoricalApprovalCommand(
                    command_id=command.command_id,
                    approval_id=approval_id,
                    round=row.round,
                    command_type=cast(
                        Literal["approval_decide", "approval_timeout"], command.command_type
                    ),
                    command_checksum=approval_authorization_checksum(_command(command))
                    if command.command_type == "approval_decide"
                    else payload_checksum(_body(command)),
                    receipts=tuple(
                        HistoricalApprovalReceipt(
                            sequence=r.receipt_sequence,
                            phase=cast(CommandPhase, r.phase),
                            result_code=r.result_code,
                            run_id=r.run_id,
                            checksum=payload_checksum(_body(r)),
                        )
                        for r in receipts
                    ),
                    authorization=authorization,
                )
            )
        round_items = []
        for key, row in rounds.items():
            decision = decisions.get(key)
            if decision is not None and decision.command_id not in commands:
                raise InvalidMutation("Approval decision has no original command")
            outcome = _outcome_from_decision(row, decision) if decision is not None else None
            item = HistoricalApprovalRound(
                approval_id=row.approval_id,
                round=row.round,
                approval_type=approvals[row.approval_id].approval_type,
                subject_digest=row.subject_digest,
                child_workflow_id=row.child_workflow_id,
                child_run_id=row.child_run_id,
                status=row.status_view,
                decision_id=decision.id if decision is not None else None,
                outcome=outcome,
                outcome_checksum=payload_checksum(outcome.model_dump(mode="json"))
                if outcome
                else None,
                command_ids=tuple(
                    sorted(
                        (c.command_id for c in command_items if (c.approval_id, c.round) == key),
                        key=str,
                    )
                ),
            )
            if parent_references_approval(source, item):
                item = item.model_copy(
                    update={"native_decision_binding": "parent_execution_reference"}
                )
            round_items.append(item)
        await current()
        async with self._sessions() as session:
            if (
                await _inventory(session, subject.tenant_id, source.task_id)
            ).checksum != original.checksum:
                raise InvalidMutation("Complete approval inventory changed during historical reads")
        await current()
        return HistoricalApprovalAuthorizationSources(
            task_id=source.task_id,
            native_source_checksum=approval_native_source_checksum(source),
            sql_source_checksum=original.checksum,
            verifier_checksum=original_approval_authorization_verifier_checksum(),
            approval_ids=tuple(sorted(approvals, key=str)),
            rounds=tuple(sorted(round_items, key=lambda r: (str(r.approval_id), r.round))),
            commands=tuple(sorted(command_items, key=lambda c: str(c.command_id))),
        )

    async def _read_authorization(
        self,
        subject: AuthorizationSubject,
        task: Task,
        approval: Approval,
        row: ApprovalRound,
        command: TaskCommand,
        decision: ApprovalDecision,
        expected: Evidence,
        current: Any,
    ) -> HistoricalApprovalAuthorization:
        from gridcrew_persistence.approval_authorizations import (
            SERVICE_VERSION,
            SOURCE,
            read_approval_authorization_bytes,
        )

        await current()
        evidence = await self._artifacts.get_evidence(subject, expected.id)
        stamp = evidence_stamp(evidence)
        doc = ApprovalDecisionAuthorizationDocument.model_validate(evidence.verification_details)
        for name in (
            "id",
            "tenant_id",
            "organization_id",
            "workspace_id",
            "source_kind",
            "source",
            "request_id",
            "service_or_model_version",
            "data_time",
            "checksum",
            "verification_status",
            "verification_details",
            "schema_version",
            "actor_id",
            "correlation_id",
            "trace_id",
        ):
            if getattr(evidence, name) != getattr(expected, name):
                raise InvalidMutation("Approval evidence differs from the complete inventory")
        outcome = _outcome_from_decision(row, decision)
        captured = _command(command)
        binding = ApprovalDecisionAuthorizationBinding.model_validate(
            decision.authorization_result.get("original_authorization")
        )
        if (
            (evidence.tenant_id, evidence.organization_id, evidence.workspace_id)
            != (task.tenant_id, task.organization_id, task.workspace_id)
            or (doc.tenant_id, doc.organization_id, doc.workspace_id)
            != (task.tenant_id, task.organization_id, task.workspace_id)
            or evidence.id != approval_authorization_identity(command.command_id)
            or (binding.evidence_id, binding.evidence_checksum) != (evidence.id, evidence.checksum)
            or (evidence.source_kind, evidence.source, evidence.schema_version)
            != (APPROVAL_AUTHORIZATION_KIND, SOURCE, 1)
            or evidence.request_id != str(evidence.id)
            or evidence.verification_status != "verified"
            or evidence.service_or_model_version != SERVICE_VERSION
            or evidence.checksum != approval_authorization_checksum(doc)
            or evidence.data_time != doc.confirmed_at
            or evidence.actor_id == command.actor_id
            or (
                doc.task_id,
                doc.approval_id,
                doc.round,
                doc.command_id,
                doc.decision_id,
                doc.actor_principal_id,
                doc.decision,
                doc.subject_digest,
            )
            != (
                task.id,
                approval.id,
                row.round,
                command.command_id,
                decision.id,
                command.actor_id,
                decision.decision,
                row.subject_digest,
            )
            or (doc.workflow_id, doc.run_id) != (row.child_workflow_id, row.child_run_id)
            or doc.command_checksum != approval_authorization_checksum(captured)
            or doc.outcome_checksum != approval_authorization_checksum(outcome)
            or not decision.decided_at <= doc.confirmed_at <= datetime.now(UTC)
            or not doc.confirmed_at < min(row.deadline_at, command.expires_at)
            or doc.object_key != approval_authorization_key(self._environment, doc)
        ):
            raise InvalidMutation("Approval evidence differs from its original human decision")

        async def before_get() -> None:
            await current()
            if evidence_stamp(await self._artifacts.get_evidence(subject, expected.id)) != stamp:
                raise InvalidMutation("Approval evidence changed before its private read")

        raw = await read_approval_authorization_bytes(
            self._blobs, doc.object_key, doc.body_checksum, doc.body_bytes, before_get=before_get
        )
        envelope = ApprovalDecisionAuthorizationEnvelope.model_validate(
            decode_json(raw, max_bytes=262144, max_depth=32, max_nodes=32768)
        )
        source = envelope.sources
        # Task's initial manifest and digest are fixed creation facts; later
        # inputs live in InputRevision. Never derive this identity from IAM.
        executor = (
            TaskAgentInputManifest.model_validate(task.input_manifest).execution_principal_id
            if approval.approval_type == "agent_plan"
            else None
        )
        fields = (
            "approval_id",
            "round",
            "target_action",
            "subject_digest",
            "input_revision_id",
            "artifact_id",
            "artifact_version",
            "risk_level",
            "approver_principal_id",
            "escalation_principal_id",
            "deadline_at",
            "child_workflow_id",
            "child_run_id",
        )
        if (
            envelope.command != captured
            or envelope.outcome != outcome
            or envelope.decision_id != decision.id
            or any(getattr(source, name) != getattr(row, name) for name in fields)
            or source.approval_type != approval.approval_type
            or (
                source.tenant_id,
                source.task_id,
                source.organization_id,
                source.workspace_id,
                source.employee_release_id,
            )
            != (
                task.tenant_id,
                task.id,
                task.organization_id,
                task.workspace_id,
                task.employee_release_id,
            )
            or source.requester_principal_id == command.actor_id
            or source.requester_principal_id != task.requester_principal_id
            or source.execution_principal_id != executor
            or source.task_input_digest != task.input_digest
            or source.task_input_manifest_checksum != payload_checksum(task.input_manifest)
            or evidence.actor_id == source.execution_principal_id
            or approval_authorization_checksum(source) != doc.source_checksum
            or len(envelope.initial.checks) + len(envelope.final.checks) != doc.check_count
            or envelope.initial.evaluator_checksum != doc.evaluator_checksum
            or envelope.final.evaluator_checksum != doc.evaluator_checksum
        ):
            raise InvalidMutation("Approval authorization original sources differ")
        violations = original_approval_decision_authorization_violations(
            envelope,
            message=ApprovalCommandMessage(
                tenant_id=task.tenant_id,
                task_id=task.id,
                approval_id=approval.id,
                command_id=command.command_id,
                round=row.round,
            ),
            command_checksum=doc.command_checksum,
            outcome_checksum=doc.outcome_checksum,
            source_checksum=doc.source_checksum,
        )
        await before_get()
        await current()
        replayed = doc.evaluator_checksum == authorization_evaluator_checksum()
        return HistoricalApprovalAuthorization(
            evidence_id=evidence.id,
            evidence_checksum=evidence.checksum,
            body_checksum=doc.body_checksum,
            command_id=command.command_id,
            command_checksum=doc.command_checksum,
            outcome_checksum=doc.outcome_checksum,
            confirmed_at=doc.confirmed_at,
            evaluator_checksum=doc.evaluator_checksum,
            verifier_checksum=original_approval_authorization_verifier_checksum(),
            check_count=doc.check_count,
            replayed_check_count=doc.check_count if replayed else 0,
            verification="original_checks_replayed" if replayed else "unavailable_evaluator",
            violations=violations or (),
        )
