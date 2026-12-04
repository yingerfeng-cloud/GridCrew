"""Atomically project a completed human return into the existing Task input chain."""

from datetime import UTC, datetime
from uuid import uuid5

from gridcrew_application import InvalidMutation, ResourceConflict, ResourceNotFound
from gridcrew_application.agent_review_feedback import review_reason_checksum
from gridcrew_application.agent_reviews import NativeTaskAgentReviewVerifier
from gridcrew_application.task_input_revisions import task_agent_revision_digest
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.model_execution import ModelExecutionBinding
from gridcrew_contracts.task_agent_approval_round import agent_approval_workflow_input
from gridcrew_contracts.task_agent_review import (
    TaskAgentReviewDocument,
    TaskAgentReviewRequest,
    task_agent_review_checksum,
)
from gridcrew_contracts.task_agent_review_values import (
    TaskAgentReviewInputSchema,
    TaskAgentReviewInputValues,
)
from gridcrew_contracts.task_commands import InputRevisionOutcome
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.input_activities import _latest_revision
from gridcrew_persistence.models import (
    ActivityOperation,
    AuditEvent,
    InputRequest,
    InputRevision,
    OutboxEvent,
    Task,
    TaskCommand,
)
from gridcrew_persistence.task_agent_approval_documents import load_approval_document
from gridcrew_persistence.task_agent_approval_rounds import SqlTaskAgentApprovalSubjects
from gridcrew_persistence.task_agent_preparation_facts import (
    bootstrap_preparation_id,
    preparation_started_at,
    read_preparation,
)
from gridcrew_persistence.task_agent_review_facts import OPERATION, read_review_document
from gridcrew_persistence.task_agent_review_sources import read_review_command

ACTION = "task:review_input_added"


class _ReviewSourceProof:
    def __init__(
        self, native: NativeTaskAgentReviewVerifier, request: TaskAgentReviewRequest
    ) -> None:
        self.native, self.request = native, request

    async def verify(self, binding: ModelExecutionBinding, request: ModelCallRequest) -> None:
        inputs = ModelCallInputs.model_validate(
            request.model_dump(exclude={"call_key", "request_hash", "budget_reservation_id"})
        )
        if binding != self.request.frame.parent or inputs != self.request.previous.inputs:
            raise InvalidMutation("Review source differs from its original model inputs")
        await self.native.verify(binding, self.request)


class SqlTaskAgentReviewInputs:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        subjects: SqlTaskAgentApprovalSubjects,
        native: NativeTaskAgentReviewVerifier,
    ) -> None:
        self.sessions, self.subjects, self.native = sessions, subjects, native

    async def open(self, request: TaskAgentReviewRequest) -> InputRevisionOutcome:
        request = TaskAgentReviewRequest.model_validate(request.model_dump())
        f, c = request.frame, request.previous.inputs.context
        await self.native.verify(f.parent, request)
        async with self.sessions() as session, session.begin():
            task = await session.scalar(
                select(Task)
                .where(Task.tenant_id == f.tenant_id, Task.id == f.task_id)
                .with_for_update()
            )
            if task is None:
                raise ResourceNotFound("Original review Task is unavailable")
            actor = await self.subjects._authorize(
                session, task, f.approval_id, escalated=f.preparation.escalation_origin is not None
            )
            await self.subjects._execution(session, task, f)
            if (
                actor.principal_id,
                c.scope.tenant_id,
                c.scope.organization_id,
                c.scope.workspace_id,
                c.release.object_id,
            ) != (
                f.execution_principal_id,
                task.tenant_id,
                task.organization_id,
                task.workspace_id,
                task.employee_release_id,
            ):
                raise InvalidMutation("Review source actor or fixed Task scope differs")
            _, preparation = await read_preparation(
                session, task, bootstrap_preparation_id(task, request.previous)
            )
            if (
                preparation.bootstrap != request.previous
                or request.paused_at < preparation_started_at(preparation)
            ):
                raise InvalidMutation(
                    "Review credit differs from its original persisted preparation"
                )
            original_task = payload_checksum(
                {
                    "manifest": task.input_manifest,
                    "digest": task.input_digest,
                    "owner": str(task.owner_principal_id),
                    "requester": str(task.requester_principal_id),
                    "risk": task.risk_level,
                }
            )
            document, stored = await load_approval_document(
                session, task, f.preparation.operation_id
            )
            if (
                f != agent_approval_workflow_input(document, stored)
                or document.request.decision.inputs != request.previous.inputs
            ):
                raise InvalidMutation("Review targets another protected plan or original cognition")
            command = await session.scalar(
                select(TaskCommand).where(
                    TaskCommand.tenant_id == task.tenant_id,
                    TaskCommand.command_id == request.outcome.command_id,
                )
            )
            if command is None:
                raise ResourceNotFound("Actual human return command is unavailable")
            reason = command.payload.get("reason")
            if not isinstance(reason, str):
                raise InvalidMutation("Actual human return reason is unavailable")
            schema = TaskAgentReviewInputSchema(
                scope=c.scope,
                task_id=task.id,
                release=c.release,
                baseline_input_digest=c.input_digest,
                input_revision=c.input_revision,
                origin=request.origin(
                    review_reason_checksum(reason), document.subject.plan_checksum
                ),
            )
            values = TaskAgentReviewInputValues(
                source_command_id=schema.origin.command_id,
                reason_checksum=schema.origin.reason_checksum,
            )
            _, outcome = await read_review_command(session, task, schema)
            if outcome != request.outcome:
                raise InvalidMutation("Review input differs from its actual completed child result")
            revision = InputRevisionOutcome(
                request_id=schema.request_id,
                revision_id=schema.revision_id,
                round=c.input_revision,
                revision=1,
                submitted_by=f.approver_principal_id,
                input_digest=task_agent_revision_digest(task.id, c.input_revision, schema, values),
            )
            fact = TaskAgentReviewDocument(
                request=request, input_schema=schema, values=values, revision=revision
            )
            body = fact.model_dump(mode="json")
            existing = await session.get(ActivityOperation, (task.tenant_id, schema.request_id))
            if existing is not None:
                if await read_review_document(session, task, schema, values) != fact:
                    raise ResourceConflict("Original review input cannot be replaced")
                await self._existing(session, task, fact, actor.actor_type.value)
            else:
                latest = await _latest_revision(session, task)
                if (c.input_digest, c.input_revision) != (
                    (latest.input_digest, latest.round + 1) if latest else (task.input_digest, 1)
                ):
                    raise InvalidMutation("Review input is not the next original input revision")
                previous = (
                    await session.scalars(
                        select(InputRequest)
                        .where(
                            InputRequest.tenant_id == task.tenant_id,
                            InputRequest.task_id == task.id,
                        )
                        .limit(7)
                    )
                ).all()
                if (
                    len(previous) > 6
                    or any(row.close_reason != "provided" for row in previous)
                    or {row.round for row in previous} != set(range(1, c.input_revision))
                ):
                    raise ResourceConflict(
                        "Another input is pending or the original chain is incomplete"
                    )
                await self.subjects._sources(
                    session,
                    task,
                    f,
                    document,
                    None,
                    source_proof=_ReviewSourceProof(self.native, request),
                )
                await self.native.verify(f.parent, request)
                session.add(
                    InputRequest(
                        id=schema.request_id,
                        tenant_id=task.tenant_id,
                        task_id=task.id,
                        round=c.input_revision,
                        schema=schema.model_dump(mode="json"),
                        baseline_input_digest=c.input_digest,
                        assignee_principal_id=f.approver_principal_id,
                        deadline_at=request.deadline,
                        close_reason="provided",
                        closed_at=request.resumed_at,
                    )
                )
                session.add(
                    InputRevision(
                        id=schema.revision_id,
                        tenant_id=task.tenant_id,
                        task_id=task.id,
                        request_id=schema.request_id,
                        round=c.input_revision,
                        revision=1,
                        submitted_by=f.approver_principal_id,
                        values=values.model_dump(mode="json"),
                        input_digest=revision.input_digest,
                        created_at=request.resumed_at,
                    )
                )
                session.add(
                    ActivityOperation(
                        tenant_id=task.tenant_id,
                        operation_id=schema.request_id,
                        task_id=task.id,
                        operation_type=OPERATION,
                        target_type="input_revision",
                        target_id=schema.revision_id,
                        request_hash=task_agent_review_checksum(request),
                        state="applied",
                        result_digest=payload_checksum(body),
                        external_receipt=body,
                        first_run_id=f.parent.run_id,
                        completed_run_id=f.parent.run_id,
                        attempt_count=1,
                        outcome_verified_at=request.resumed_at,
                    )
                )
                summary = self._summary(fact)
                session.add(
                    AuditEvent(
                        id=uuid5(schema.request_id, "audit"),
                        tenant_id=task.tenant_id,
                        organization_id=task.organization_id,
                        workspace_id=task.workspace_id,
                        actor_id=actor.principal_id,
                        actor_type=actor.actor_type.value,
                        action=ACTION,
                        object_type="input_revision",
                        object_id=schema.revision_id,
                        before_summary=None,
                        after_summary=summary,
                        reason="Temporal observed completed human changes request",
                        result="success",
                        policy_versions=["m3:completed-review-input-v1"],
                        schema_version=1,
                        correlation_id=f.correlation_id,
                        trace_id=f.trace_id,
                        occurred_at=request.resumed_at,
                    )
                )
                session.add(
                    OutboxEvent(
                        event_id=uuid5(schema.request_id, "event"),
                        event_type="gridcrew.task.review_input.v1",
                        schema_version=1,
                        tenant_id=task.tenant_id,
                        organization_id=task.organization_id,
                        workspace_id=task.workspace_id,
                        actor_id=actor.principal_id,
                        actor_type=actor.actor_type.value,
                        occurred_at=request.resumed_at,
                        producer="gridcrew-worker-tool",
                        correlation_id=f.correlation_id,
                        trace_id=f.trace_id,
                        causation_id=None,
                        idempotency_key=f"task-agent-review-input:{schema.request_id}",
                        aggregate_type="task",
                        aggregate_id=task.id,
                        aggregate_version=c.input_revision,
                        payload={"aggregate_id": str(task.id), "result": summary},
                        status="pending",
                        attempt_count=0,
                        available_at=request.resumed_at,
                    )
                )
                await session.flush()
            await self.subjects._authorize(
                session, task, f.approval_id, escalated=f.preparation.escalation_origin is not None
            )
            await self.subjects._execution(session, task, f)
            if await read_review_command(session, task, schema) != (reason, outcome):
                raise ResourceConflict("Human review changed during input projection")
            current = await session.scalar(
                select(Task)
                .where(Task.tenant_id == f.tenant_id, Task.id == f.task_id)
                .execution_options(populate_existing=True)
            )
            if (
                current is None
                or (current.organization_id, current.workspace_id, current.employee_release_id)
                != (c.scope.organization_id, c.scope.workspace_id, c.release.object_id)
                or original_task
                != payload_checksum(
                    {
                        "manifest": current.input_manifest,
                        "digest": current.input_digest,
                        "owner": str(current.owner_principal_id),
                        "requester": str(current.requester_principal_id),
                        "risk": current.risk_level,
                    }
                )
            ):
                raise ResourceConflict("Original Task changed during review projection")
            await self.native.verify(f.parent, request)
            if datetime.now(UTC) >= request.deadline:
                raise InvalidMutation("Original review automatic credit expired")
            return revision

    @staticmethod
    def _summary(fact: TaskAgentReviewDocument) -> dict[str, object]:
        return {
            **fact.revision.model_dump(mode="json"),
            "approval_id": str(fact.request.frame.approval_id),
            "command_id": str(fact.input_schema.origin.command_id),
            "subject_digest": fact.input_schema.origin.subject_digest,
            "schema_checksum": payload_checksum(fact.input_schema.model_dump(mode="json")),
            "origin_checksum": payload_checksum(fact.input_schema.origin.model_dump(mode="json")),
        }

    async def _existing(
        self, session: AsyncSession, task: Task, fact: TaskAgentReviewDocument, actor_type: str
    ) -> None:
        s, r = fact.input_schema, fact.revision
        opening = await session.get(InputRequest, s.request_id)
        revision = await session.get(InputRevision, s.revision_id)
        audit = await session.get(AuditEvent, uuid5(s.request_id, "audit"))
        event = await session.get(OutboxEvent, uuid5(s.request_id, "event"))
        if (
            opening is None
            or revision is None
            or audit is None
            or event is None
            or (
                opening.tenant_id,
                opening.task_id,
                opening.round,
                opening.schema,
                opening.baseline_input_digest,
                opening.assignee_principal_id,
                opening.deadline_at,
                opening.close_reason,
                opening.closed_at,
            )
            != (
                task.tenant_id,
                task.id,
                s.input_revision,
                s.model_dump(mode="json"),
                s.baseline_input_digest,
                r.submitted_by,
                s.origin.deadline,
                "provided",
                s.origin.resumed_at,
            )
            or (
                revision.tenant_id,
                revision.task_id,
                revision.request_id,
                revision.round,
                revision.revision,
                revision.submitted_by,
                revision.input_digest,
                revision.values,
                revision.created_at,
            )
            != (
                task.tenant_id,
                task.id,
                s.request_id,
                r.round,
                1,
                r.submitted_by,
                r.input_digest,
                fact.values.model_dump(mode="json"),
                s.origin.resumed_at,
            )
            or (audit.tenant_id, audit.object_id, audit.action, audit.after_summary)
            != (task.tenant_id, s.revision_id, ACTION, self._summary(fact))
            or (
                audit.organization_id,
                audit.workspace_id,
                audit.actor_id,
                audit.actor_type,
                audit.object_type,
                audit.result,
                audit.policy_versions,
                audit.occurred_at,
                audit.correlation_id,
                audit.trace_id,
            )
            != (
                task.organization_id,
                task.workspace_id,
                fact.request.frame.execution_principal_id,
                actor_type,
                "input_revision",
                "success",
                ["m3:completed-review-input-v1"],
                s.origin.resumed_at,
                fact.request.frame.correlation_id,
                fact.request.frame.trace_id,
            )
            or (event.tenant_id, event.aggregate_id, event.payload)
            != (
                task.tenant_id,
                task.id,
                {"aggregate_id": str(task.id), "result": self._summary(fact)},
            )
            or (
                event.organization_id,
                event.workspace_id,
                event.actor_id,
                event.actor_type,
                event.event_type,
                event.schema_version,
                event.producer,
                event.aggregate_type,
                event.aggregate_version,
                event.occurred_at,
                event.correlation_id,
                event.trace_id,
                event.idempotency_key,
            )
            != (
                task.organization_id,
                task.workspace_id,
                fact.request.frame.execution_principal_id,
                actor_type,
                "gridcrew.task.review_input.v1",
                1,
                "gridcrew-worker-tool",
                "task",
                s.input_revision,
                s.origin.resumed_at,
                fact.request.frame.correlation_id,
                fact.request.frame.trace_id,
                f"task-agent-review-input:{s.request_id}",
            )
        ):
            raise ResourceConflict("Original review revision or audit/event graph changed")
