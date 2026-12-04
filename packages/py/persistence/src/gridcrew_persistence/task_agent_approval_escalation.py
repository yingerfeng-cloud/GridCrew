"""Prepare one governed escalation using the original checked plan and timeout sources."""

from datetime import UTC, datetime
from uuid import uuid5

from gridcrew_application import InvalidMutation, ResourceConflict, ResourceNotFound
from gridcrew_application.approval_escalation import NativeApprovalEscalationVerifier
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.model_execution import ModelExecutionBinding
from gridcrew_contracts.task_agent_approval import (
    TaskAgentApprovalDocument,
    TaskAgentApprovalReference,
)
from gridcrew_contracts.task_agent_approval_round import agent_approval_workflow_input
from gridcrew_contracts.task_agent_escalation import (
    TaskAgentEscalationRequest,
    task_agent_escalation_checksum,
)
from gridcrew_contracts.task_agent_inputs import TaskAgentInputManifest
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.approval_timeout_facts import read_approval_timeout
from gridcrew_persistence.input_activities import _latest_revision
from gridcrew_persistence.models import ActivityOperation, AuditEvent, OutboxEvent, Task
from gridcrew_persistence.task_agent_approval_documents import (
    ESCALATION_OPERATION,
    load_approval_document,
)
from gridcrew_persistence.task_agent_approval_rounds import SqlTaskAgentApprovalSubjects


class _EscalationSourceProof:
    def __init__(
        self,
        native: NativeApprovalEscalationVerifier,
        request: TaskAgentEscalationRequest,
        inputs: ModelCallInputs,
    ) -> None:
        self.native, self.request, self.inputs = native, request, inputs

    async def verify(self, binding: ModelExecutionBinding, request: ModelCallRequest) -> None:
        if (
            binding != self.request.source.parent
            or ModelCallInputs.model_validate(
                request.model_dump(exclude={"call_key", "request_hash", "budget_reservation_id"})
            )
            != self.inputs
        ):
            raise InvalidMutation("Escalation source differs from its original model inputs")
        await self.native.verify(binding, self.request)


class SqlTaskAgentApprovalEscalation:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        subjects: SqlTaskAgentApprovalSubjects,
        native: NativeApprovalEscalationVerifier,
    ) -> None:
        self.sessions, self.subjects, self.native = sessions, subjects, native

    async def prepare(self, request: TaskAgentEscalationRequest) -> TaskAgentApprovalReference:
        request = TaskAgentEscalationRequest.model_validate(request.model_dump())
        source = request.source
        await self.native.verify(source.parent, request)
        async with self.sessions() as session, session.begin():
            task = await session.scalar(
                select(Task)
                .where(Task.tenant_id == source.tenant_id, Task.id == source.task_id)
                .with_for_update()
            )
            if task is None:
                raise ResourceNotFound("Escalation Task is unavailable")
            original_owner, original_requester = (
                task.owner_principal_id,
                task.requester_principal_id,
            )
            actor = await self.subjects._authorize(
                session, task, source.approval_id, escalated=True
            )
            await self.subjects._execution(session, task, source)
            manifest = TaskAgentInputManifest.model_validate(task.input_manifest)
            if (
                source.execution_principal_id,
                source.approver_principal_id,
                source.escalation_principal_id,
            ) != (
                manifest.execution_principal_id,
                manifest.approver_principal_id,
                manifest.escalation_principal_id,
            ):
                raise InvalidMutation(
                    "Escalation cannot replace the original independent assignments"
                )
            original, stored = await load_approval_document(
                session, task, source.preparation.operation_id
            )
            if (
                agent_approval_workflow_input(original, stored) != source
                or request.original_deadline != original.request.decision.inputs.deadline
            ):
                raise InvalidMutation(
                    "Escalation targets another original preparation or time budget"
                )
            outcome = await read_approval_timeout(session, task, source, request.child_run_id)
            if outcome != request.outcome:
                raise InvalidMutation("Escalation differs from the actual completed child outcome")
            revision = await _latest_revision(session, task)
            if (source.input_digest, source.input_revision_id) != (
                (revision.input_digest, revision.id) if revision else (task.input_digest, None)
            ):
                raise InvalidMutation("Escalation targets a superseded input revision")
            opening = original.request.model_copy(
                update={
                    "round": 2,
                    "approver_principal_id": source.escalation_principal_id,
                    "escalation_principal_id": None,
                    "deadline_at": request.deadline_at,
                }
            )
            identity = uuid5(source.approval_id, "round:2")
            existing = await session.get(ActivityOperation, (task.tenant_id, identity))
            await self.subjects._sources(
                session,
                task,
                source,
                original,
                None,
                source_proof=_EscalationSourceProof(
                    self.native, request, original.request.decision.inputs
                ),
            )
            if existing is not None:
                document, reference = await load_approval_document(session, task, identity)
                if document.escalation_origin != request.origin() or document.request != opening:
                    raise ResourceConflict("Original escalation cannot be replaced")
                await self._existing_graph(
                    session, task, document, reference, actor.actor_type.value
                )
            else:
                now = datetime.now(UTC)
                if now >= request.control_deadline:
                    raise InvalidMutation("Escalation control preparation expired")
                document = TaskAgentApprovalDocument(
                    request=opening,
                    subject=original.subject,
                    parameters=original.parameters,
                    binding=original.binding,
                    prepared_at=now,
                    escalation_origin=request.origin(),
                )
                body = document.model_dump(mode="json")
                session.add(
                    ActivityOperation(
                        tenant_id=task.tenant_id,
                        operation_id=identity,
                        task_id=task.id,
                        operation_type=ESCALATION_OPERATION,
                        target_type="employee_release",
                        target_id=task.employee_release_id,
                        request_hash=task_agent_escalation_checksum(request),
                        state="applied",
                        external_receipt=body,
                        result_digest=payload_checksum(body),
                        first_run_id=source.parent.run_id,
                        completed_run_id=source.parent.run_id,
                        attempt_count=1,
                        outcome_verified_at=now,
                    )
                )
                await session.flush()
                _, reference = await load_approval_document(session, task, identity)
                summary = self._summary(document, reference)
                session.add(
                    AuditEvent(
                        id=uuid5(identity, "audit"),
                        tenant_id=task.tenant_id,
                        organization_id=task.organization_id,
                        workspace_id=task.workspace_id,
                        actor_id=actor.principal_id,
                        actor_type=actor.actor_type.value,
                        action="approval:escalation_prepared",
                        object_type="approval",
                        object_id=source.approval_id,
                        before_summary={"round": 1, "status_view": "timed_out"},
                        after_summary=summary,
                        reason="Temporal selected the original preassigned escalation",
                        result="success",
                        policy_versions=["m3:approval-escalation-v1"],
                        schema_version=1,
                        correlation_id=source.correlation_id,
                        trace_id=source.trace_id,
                        occurred_at=now,
                    )
                )
                session.add(
                    OutboxEvent(
                        event_id=uuid5(identity, "event"),
                        event_type="gridcrew.approval.escalation_prepared.v1",
                        schema_version=1,
                        tenant_id=task.tenant_id,
                        organization_id=task.organization_id,
                        workspace_id=task.workspace_id,
                        actor_id=actor.principal_id,
                        actor_type=actor.actor_type.value,
                        occurred_at=now,
                        producer="gridcrew-worker-tool",
                        correlation_id=source.correlation_id,
                        trace_id=source.trace_id,
                        causation_id=None,
                        idempotency_key=f"task-agent-approval-escalate:{identity}",
                        aggregate_type="approval",
                        aggregate_id=source.approval_id,
                        aggregate_version=2,
                        payload={"aggregate_id": str(source.approval_id), "result": summary},
                        status="pending",
                        attempt_count=0,
                        available_at=now,
                    )
                )
                await session.flush()
            await self.subjects._authorize(session, task, source.approval_id, escalated=True)
            await self.subjects._execution(session, task, source)
            if (
                await read_approval_timeout(session, task, source, request.child_run_id)
                != request.outcome
            ):
                raise ResourceConflict("Original timeout changed during escalation preparation")
            current = await session.scalar(
                select(Task)
                .where(Task.tenant_id == source.tenant_id, Task.id == source.task_id)
                .execution_options(populate_existing=True)
            )
            latest = await _latest_revision(session, task)
            if (
                current is None
                or (current.owner_principal_id, current.requester_principal_id)
                != (original_owner, original_requester)
                or (
                    current.organization_id,
                    current.workspace_id,
                    current.employee_release_id,
                    current.input_digest,
                    current.input_manifest,
                    current.risk_level,
                )
                != (
                    document.subject.scope.organization_id,
                    document.subject.scope.workspace_id,
                    document.subject.release.object_id,
                    payload_checksum(manifest.model_dump(mode="json")),
                    manifest.model_dump(mode="json"),
                    document.subject.task_risk_level,
                )
                or (source.input_digest, source.input_revision_id)
                != ((latest.input_digest, latest.id) if latest else (task.input_digest, None))
            ):
                raise ResourceConflict(
                    "Original Task inputs, scope or risk changed during escalation"
                )
            await self.native.verify(source.parent, request)
            return reference

    @staticmethod
    def _summary(
        document: TaskAgentApprovalDocument, reference: TaskAgentApprovalReference
    ) -> dict[str, object]:
        assert document.escalation_origin is not None
        return {
            "operation_id": str(reference.operation_id),
            "round": 2,
            "subject_digest": reference.subject_checksum,
            "document_checksum": reference.document_checksum,
            "source_round": 1,
            "source_subject_digest": document.escalation_origin.source_subject_digest,
            "timeout_outcome_checksum": document.escalation_origin.timeout_outcome_checksum,
            "approver_principal_id": str(document.request.approver_principal_id),
        }

    async def _existing_graph(
        self,
        session: AsyncSession,
        task: Task,
        document: TaskAgentApprovalDocument,
        reference: TaskAgentApprovalReference,
        actor_type: str,
    ) -> None:
        audit = await session.get(AuditEvent, uuid5(reference.operation_id, "audit"))
        event = await session.get(OutboxEvent, uuid5(reference.operation_id, "event"))
        summary = self._summary(document, reference)
        if (
            audit is None
            or event is None
            or (
                audit.tenant_id,
                audit.object_id,
                audit.after_summary,
                audit.actor_id,
                audit.actor_type,
            )
            != (
                task.tenant_id,
                reference.approval_id,
                summary,
                document.request.decision.inputs.context.actor_principal_id,
                actor_type,
            )
            or (
                event.tenant_id,
                event.aggregate_id,
                event.payload,
                event.actor_id,
                event.actor_type,
            )
            != (
                task.tenant_id,
                reference.approval_id,
                {"aggregate_id": str(reference.approval_id), "result": summary},
                audit.actor_id,
                actor_type,
            )
            or (
                audit.organization_id,
                audit.workspace_id,
                audit.action,
                audit.object_type,
                audit.result,
                audit.policy_versions,
                audit.schema_version,
                audit.occurred_at,
                audit.correlation_id,
                audit.trace_id,
            )
            != (
                task.organization_id,
                task.workspace_id,
                "approval:escalation_prepared",
                "approval",
                "success",
                ["m3:approval-escalation-v1"],
                1,
                document.prepared_at,
                document.request.correlation_id,
                document.request.trace_id,
            )
            or (
                event.organization_id,
                event.workspace_id,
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
                "gridcrew.approval.escalation_prepared.v1",
                1,
                "gridcrew-worker-tool",
                "approval",
                2,
                document.prepared_at,
                document.request.correlation_id,
                document.request.trace_id,
                f"task-agent-approval-escalate:{reference.operation_id}",
            )
        ):
            raise ResourceConflict("Original escalation audit and Outbox graph differs")
