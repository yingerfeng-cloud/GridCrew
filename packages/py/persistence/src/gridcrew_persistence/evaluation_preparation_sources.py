"""Read complete original preparation operations under current Task/execution rights."""

import asyncio
import json
from typing import Any
from uuid import UUID, uuid5

from gridcrew_application import (
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSubject,
    IdempotencyConflict,
    InvalidMutation,
    ResourceAttributes,
    ResourceNotFound,
    ResourceScope,
)
from gridcrew_application.evaluation_approval_authorizations import approval_native_source_checksum
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_application.model_call_queries import TaskReadAuthority
from gridcrew_application.policy import Action
from gridcrew_application.task_agent_plans import task_agent_input_schema
from gridcrew_application.tasks import TaskRecord
from gridcrew_contracts.evaluation_native import (
    EvaluationCaseNativeSources,
    NativePreparationFact,
    NativeRestoreFact,
    NativeResumeFact,
)
from gridcrew_contracts.evaluation_preparations import (
    EvaluationCasePreparationSources,
    HistoricalHumanOpening,
    HistoricalTaskPlanRead,
    HistoricalTaskPreparation,
    HistoricalTaskStart,
)
from gridcrew_contracts.task_agent_approval_round import (
    TaskAgentApprovalWorkflowInput,
    agent_approval_workflow_input,
)
from gridcrew_contracts.task_agent_handoff import handoff_input_schema
from gridcrew_contracts.task_agent_input_opening import TaskAgentInputOpenRequest
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.evaluation_cognition import read_cognitions
from gridcrew_persistence.evaluation_control_completions import read_control_completions
from gridcrew_persistence.evaluation_model_sources import _value
from gridcrew_persistence.evaluation_plan_reads import read_plan_reads
from gridcrew_persistence.evaluation_registration_sources import read_task_registration
from gridcrew_persistence.evaluation_task_start_sources import read_task_start
from gridcrew_persistence.evaluation_task_withdrawals import read_withdrawals
from gridcrew_persistence.input_activities import _request_id
from gridcrew_persistence.models import ActivityOperation, InputRequest, Task
from gridcrew_persistence.selected_permissions import require_current_actions
from gridcrew_persistence.task_agent_approval_documents import load_approval_document
from gridcrew_persistence.task_agent_preparation_facts import read_preparation

_KINDS = ("task_agent_prepare", "task_agent_resume", "task_agent_restore")


def _stamp(row: Any) -> str:
    return payload_checksum(
        {key: _value(getattr(row, key)) for key in row.__mapper__.column_attrs.keys()}
    )


def _native_operation_ids(source: EvaluationCaseNativeSources) -> tuple[UUID, ...]:
    identities: set[UUID] = set()
    for run in source.runs:
        for activity in run.activities:
            fact = activity.fact
            bootstrap = (
                fact.result.agent
                if isinstance(fact, (NativePreparationFact, NativeRestoreFact))
                and fact.result is not None
                else fact.result
                if isinstance(fact, NativeResumeFact)
                else None
            )
            if bootstrap is not None and bootstrap.preparation_operation_id is not None:
                identities.add(bootstrap.preparation_operation_id)
    if len(identities) > 64:
        raise InvalidMutation("Preparation native operation inventory exceeds its bound")
    return tuple(sorted(identities))


async def _operations(
    session: AsyncSession, tenant: UUID, task: UUID, native_ids: tuple[UUID, ...]
) -> tuple[ActivityOperation, ...]:
    rows = tuple(
        await session.scalars(
            select(ActivityOperation)
            .where(
                ActivityOperation.tenant_id == tenant,
                ActivityOperation.task_id == task,
                or_(
                    ActivityOperation.operation_type.in_(_KINDS),
                    ActivityOperation.operation_id.in_(native_ids),
                ),
            )
            .order_by(ActivityOperation.operation_id)
            .limit(65)
            .execution_options(populate_existing=True)
        )
    )
    if len(rows) > 64 or len({row.operation_id for row in rows}) != len(rows):
        raise InvalidMutation("Preparation SQL operation inventory exceeds its complete bound")
    total = 0
    for row in rows:
        if (row.tenant_id, row.task_id) != (tenant, task) or row.operation_type not in _KINDS:
            raise InvalidMutation("Preparation SQL inventory contains an unrelated operation")
        size = len(json.dumps(row.external_receipt, ensure_ascii=False).encode())
        total += size
        if size > 262144 or total > 8388608:
            raise InvalidMutation("Preparation source documents exceed their complete byte bound")
    return rows


async def _input_openings(
    session: AsyncSession,
    task: Task,
    start: HistoricalTaskStart | None,
    plan_reads: tuple[HistoricalTaskPlanRead, ...],
) -> tuple[HistoricalHumanOpening, ...]:
    if start is None:
        return ()
    openings = []
    for plan_read in plan_reads:
        doc = plan_read.document
        if doc.result.disposition not in {"request_input", "handoff"}:
            continue
        revision = doc.request.inputs.context.input_revision
        row = await session.scalar(
            select(InputRequest)
            .where(
                InputRequest.tenant_id == task.tenant_id,
                InputRequest.task_id == task.id,
                InputRequest.round == revision,
            )
            .execution_options(populate_existing=True)
        )
        if row is None:
            continue
        request = TaskAgentInputOpenRequest(
            decision=doc.request,
            plan_checksum=payload_checksum(doc.result.model_dump(mode="json")),
            input_round=revision,
            assignee_principal_id=row.assignee_principal_id,
            deadline_at=row.deadline_at,
            correlation_id=start.request.correlation_id,
            trace_id=start.request.trace_id,
        )
        schema = (
            handoff_input_schema(request, doc.result)
            if doc.result.disposition == "handoff"
            else task_agent_input_schema(doc.request, doc.result)
        )
        opened = request.opened_input()
        if (
            row.schema != schema.model_dump(mode="json")
            or row.id != _request_id(opened)
            or row.baseline_input_digest != opened.baseline_input_digest
            or row.assignee_principal_id != start.requester_principal_id
        ):
            raise InvalidMutation(
                "Human input differs from its original scoped Task and checked plan"
            )
        openings.append(
            HistoricalHumanOpening(
                native_run_id=doc.binding.run_id,
                request=request,
                source_checksum=payload_checksum(
                    [plan_read.row_checksum, start.row_checksum, _stamp(row)]
                ),
            )
        )
    return tuple(openings)


async def _approval_frames(
    session: AsyncSession, task: Task, source: EvaluationCaseNativeSources
) -> tuple[tuple[TaskAgentApprovalWorkflowInput, HistoricalHumanOpening], ...]:
    inventory = source.approval_authorizations
    if inventory is None:
        return ()
    if (inventory.task_id, inventory.native_source_checksum) != (
        task.id,
        approval_native_source_checksum(source),
    ):
        raise InvalidMutation("Approval inventory belongs to a different native Task")
    parents = {
        (child.workflow_id, child.run_id): (child.parent_workflow_id, child.parent_run_id)
        for run in source.runs
        if run.descendant_histories is not None
        for child in run.descendant_histories.runs
    }
    frames = []
    for row in inventory.rounds:
        parent = parents.get((row.child_workflow_id, row.child_run_id))
        if row.approval_type != "agent_plan" or parent is None:
            continue
        operation_id = uuid5(row.approval_id, f"round:{row.round}")
        operation = await session.get(
            ActivityOperation, (task.tenant_id, operation_id), populate_existing=True
        )
        if operation is None:
            continue
        try:
            document, reference = await load_approval_document(session, task, operation_id)
        except ResourceNotFound:
            continue
        frame = agent_approval_workflow_input(document, reference)
        if (
            (frame.tenant_id, frame.task_id, frame.approval_id, frame.round)
            != (task.tenant_id, task.id, row.approval_id, row.round)
            or (frame.child_workflow_id, frame.subject_digest)
            != (row.child_workflow_id, row.subject_digest)
            or (frame.parent.workflow_id, frame.parent.run_id) != parent
        ):
            raise InvalidMutation("Approval preparation differs from the original human round")
        frames.append(
            (
                frame,
                HistoricalHumanOpening(
                    native_run_id=frame.parent.run_id,
                    request=document.request,
                    source_checksum=reference.document_checksum,
                ),
            )
        )
    return tuple(frames)


class SqlEvaluationPreparationSources:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        authorization: AuthorizationService,
        tasks: TaskReadAuthority,
    ) -> None:
        self._sessions, self._authorization, self._tasks = sessions, authorization, tasks

    async def _authorize(
        self, subject: AuthorizationSubject, source: EvaluationCaseNativeSources
    ) -> TaskRecord:
        task = await self._tasks.get_task(subject, source.task_id)
        first = source.runs[0].target
        if (task.tenant_id, task.id, task.organization_id, task.workspace_id) != (
            subject.tenant_id,
            source.task_id,
            first.organization_id,
            first.workspace_id,
        ) or first.tenant_id != subject.tenant_id:
            raise AuthorizationDenied(
                "Preparation sources require their current original Task scope"
            )
        context, decision = await self._authorization.authorize(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            request=AuthorizationRequest(
                Action.EXECUTION_READ.value,
                "workflow_execution",
                task.id,
                ResourceScope(task.tenant_id, task.organization_id, task.workspace_id),
            ),
            resource=ResourceAttributes(
                task.owner_principal_id, task.execution.state if task.execution else "pending"
            ),
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if (
            context is None
            or not decision.allowed
            or (context.tenant_id, context.principal_id, context.actor_type)
            != (subject.tenant_id, subject.principal_id, subject.actor_type)
        ):
            raise AuthorizationDenied(
                "Preparation sources require current execution read permission"
            )
        approvals = source.approval_authorizations
        if approvals is not None and approvals.rounds:
            scope = ResourceScope(task.tenant_id, task.organization_id, task.workspace_id)
            attrs = ResourceAttributes(
                task.owner_principal_id, task.execution.state if task.execution else "pending"
            )
            await require_current_actions(
                self._authorization,
                subject,
                tuple(
                    (AuthorizationRequest("approval:read", "approval", approval_id, scope), attrs)
                    for approval_id in sorted({r.approval_id for r in approvals.rounds})
                ),
            )
        return task

    async def read(
        self, subject: AuthorizationSubject, source: EvaluationCaseNativeSources
    ) -> EvaluationCasePreparationSources:
        try:
            async with asyncio.timeout(15):
                return await self._read(subject, source)
        except (ValueError, TypeError, KeyError, TimeoutError, IdempotencyConflict):
            raise InvalidMutation(
                "Original preparation sources are invalid or unavailable"
            ) from None

    async def _read(
        self, subject: AuthorizationSubject, source: EvaluationCaseNativeSources
    ) -> EvaluationCasePreparationSources:
        source = EvaluationCaseNativeSources.model_validate(source.model_dump())
        task_record = await self._authorize(subject, source)
        if source.runs[-1].status in {"running", "continued_as_new"}:
            raise InvalidMutation("Preparation sources require the complete closed native chain")
        ids = _native_operation_ids(source)
        runs = {run.target.run_id: run.target for run in source.runs}
        prepared = []
        async with self._sessions() as session:
            task = await session.get(Task, source.task_id, populate_existing=True)
            if task is None or (
                task.tenant_id,
                task.id,
                task.organization_id,
                task.workspace_id,
            ) != (
                task_record.tenant_id,
                task_record.id,
                task_record.organization_id,
                task_record.workspace_id,
            ):
                raise InvalidMutation("Preparation Task SQL source is missing or differs")
            task_stamp = _stamp(task)
            start, start_stamps = await read_task_start(
                session, task, task_record, source.runs[0].target
            )
            registration, registration_stamps = await read_task_registration(session, task, source)
            controls, control_stamps = await read_control_completions(session, task, source)
            plan_reads, plan_stamps = await read_plan_reads(session, task, source)
            cognitions, cognition_stamps = await read_cognitions(session, task, source)
            approvals = await _approval_frames(session, task, source)
            approval_frames = tuple(frame for frame, _ in approvals)
            input_openings = await _input_openings(session, task, start, plan_reads)
            withdrawals = await read_withdrawals(session, task, source)
            rows = await _operations(session, subject.tenant_id, source.task_id, ids)
            stamps = tuple(_stamp(row) for row in rows)
            for row in rows:
                original, doc = await read_preparation(session, task, row.operation_id)
                target = runs.get(original.first_run_id or "")
                if (
                    target is None
                    or original.result_digest is None
                    or original.completed_run_id != original.first_run_id
                ):
                    raise InvalidMutation("Preparation receipt belongs to another original Run")
                item = HistoricalTaskPreparation(
                    operation_id=original.operation_id,
                    native_run_id=target.run_id,
                    receipt_checksum=original.result_digest,
                    row_checksum=_stamp(original),
                    document=doc,
                )
                try:
                    item.validate_target(target)
                except ValueError:
                    raise InvalidMutation(
                        "Preparation receipt belongs to another original Run"
                    ) from None
                prepared.append(item)
            if await self._authorize(subject, source) != task_record:
                raise InvalidMutation("Current Task changed during preparation source reads")
            current = await _operations(session, subject.tenant_id, source.task_id, ids)
            current_start, current_start_stamps = await read_task_start(
                session, task, task_record, source.runs[0].target
            )
            current_registration, current_registration_stamps = await read_task_registration(
                session, task, source
            )
            current_controls, current_control_stamps = await read_control_completions(
                session, task, source
            )
            current_plan_reads, current_plan_stamps = await read_plan_reads(session, task, source)
            current_cognitions, current_cognition_stamps = await read_cognitions(
                session, task, source
            )
            task = await session.get(Task, source.task_id, populate_existing=True)
            if (
                tuple(_stamp(row) for row in current) != stamps
                or current_start_stamps != start_stamps
                or current_start != start
                or current_registration_stamps != registration_stamps
                or current_registration != registration
                or current_control_stamps != control_stamps
                or current_controls != controls
                or current_plan_stamps != plan_stamps
                or current_plan_reads != plan_reads
                or current_cognition_stamps != cognition_stamps
                or current_cognitions != cognitions
                or task is None
                or _stamp(task) != task_stamp
                or await _approval_frames(session, task, source) != approvals
                or await _input_openings(session, task, current_start, current_plan_reads)
                != input_openings
                or await read_withdrawals(session, task, source) != withdrawals
            ):
                raise InvalidMutation("Preparation source inventory changed during reads")
        if await self._authorize(subject, source) != task_record:
            raise InvalidMutation("Preparation source authority changed after SQL reads")
        return EvaluationCasePreparationSources(
            run_id=source.run_id,
            run_checksum=source.run_checksum,
            round_number=source.round_number,
            case_id=source.case_id,
            task_id=source.task_id,
            native_source_checksum=native_model_source_checksum(source),
            source_checksum=payload_checksum(
                {
                    "task": task_stamp,
                    "rows": stamps,
                    "start": start_stamps,
                    **({"registration": registration_stamps} if registration_stamps else {}),
                    **({"controls": control_stamps} if control_stamps else {}),
                    **({"plan_reads": plan_stamps} if plan_stamps else {}),
                    **({"cognitions": cognition_stamps} if cognition_stamps else {}),
                    **(
                        {"input_openings": [o.source_checksum for o in input_openings]}
                        if input_openings
                        else {}
                    ),
                    **(
                        {"withdrawals": [w.source_checksum for w in withdrawals]}
                        if withdrawals
                        else {}
                    ),
                    **(
                        {
                            "approval_receipts": [
                                f.preparation.document_checksum for f in approval_frames
                            ]
                        }
                        if approval_frames
                        else {}
                    ),
                }
            ),
            preparations=tuple(prepared),
            start=start,
            registration=registration,
            controls=controls,
            plan_reads=plan_reads,
            cognitions=cognitions,
            approval_frames=approval_frames,
            withdrawals=withdrawals,
            human_openings=(
                *input_openings,
                *(o for frame, o in approvals if not frame.preparation.escalation_origin),
            ),
        )
