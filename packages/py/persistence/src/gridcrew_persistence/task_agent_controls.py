"""Original Task result projection and owned delivery compensation; never a scheduler."""

from datetime import UTC, datetime
from uuid import NAMESPACE_URL, UUID, uuid5

from gridcrew_application import (
    ActorContext,
    ArtifactService,
    AuthenticationMethod,
    AuthorizationService,
    MutationMetadata,
    ResourceConflict,
)
from gridcrew_application.approval_cancellation import NativeApprovalCancellationVerifier
from gridcrew_application.task_delivery import (
    task_delivery_operation_id,
    task_delivery_request_hash,
)
from gridcrew_application.task_input_revisions import (
    parse_agent_input_revision,
    task_agent_revision_digest,
)
from gridcrew_contracts import (
    CompensateTaskResult,
    PrepareTaskActivityResult,
    RecordTaskResultInput,
    TaskWorkflowInput,
)
from gridcrew_contracts.task_agent_compensation import (
    AGENT_COMPENSATION_KIND,
    AGENT_COMPENSATION_SOURCE,
    TaskAgentCompensationEvidence,
)
from gridcrew_contracts.task_agent_handoff_values import TaskAgentHandoffInputSchema
from gridcrew_contracts.task_agent_input_values import (
    TaskAgentInputRequestSchema,
)
from gridcrew_contracts.task_publication_dispatches import (
    PUBLICATION_SEND_OPERATION,
    TaskPublicationSendDocument,
)
from gridcrew_contracts.task_publication_recovery import TaskPublicationResolutionReference
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.change_log import append_change
from gridcrew_persistence.dispatch import _append_execution_event
from gridcrew_persistence.input_activities import _latest_revision
from gridcrew_persistence.models import (
    ActivityOperation,
    CompensationReceipt,
    Evidence,
    InputRequest,
    Task,
)
from gridcrew_persistence.task_agent_approval_cancellation import SqlTaskAgentApprovalCancellation
from gridcrew_persistence.task_agent_control_completions import capture_control_completion
from gridcrew_persistence.task_agent_control_facts import (
    TaskAgentControlContext,
    delivered_facts,
    read_delivery_for_result,
    task_control_context,
    task_delivery_operation,
)
from gridcrew_persistence.task_agent_delivery_publication import lock_delivery_operation
from gridcrew_persistence.task_agent_handoffs import read_handoff_preparation
from gridcrew_persistence.task_agent_registration import capture_result_registration
from gridcrew_persistence.task_publication_recovery import SqlTaskPublicationRecovery

_ACTION = "abandon_agent_delivery"


def _compensation_id(request: TaskWorkflowInput) -> UUID:
    original = task_delivery_operation_id(request.tenant_id, request.task_id)
    return uuid5(NAMESPACE_URL, f"gridcrew/task/agent-delivery/{original}/{_ACTION}/v1")


def _compensation_hash(request: TaskWorkflowInput) -> str:
    return payload_checksum(
        {
            "tenant_id": str(request.tenant_id),
            "task_id": str(request.task_id),
            "original_operation_id": str(
                task_delivery_operation_id(request.tenant_id, request.task_id)
            ),
            "action": _ACTION,
        }
    )


async def require_no_unhandled_publication(
    session: AsyncSession,
    request: TaskWorkflowInput,
    *,
    resolutions: SqlTaskPublicationRecovery | None = None,
    task: Task | None = None,
    run_id: str | None = None,
    reauthorize: bool = True,
) -> TaskPublicationResolutionReference | None:
    """Serialize with physical sends; no-delivery cannot erase an authorized external PUT."""
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
        {"key": f"capability-attempt-task:{request.tenant_id}:{request.task_id}"},
    )
    rows = await session.scalars(
        select(ActivityOperation).where(
            ActivityOperation.tenant_id == request.tenant_id,
            ActivityOperation.task_id == request.task_id,
            ActivityOperation.operation_type == PUBLICATION_SEND_OPERATION,
        )
    )
    writes = 0
    for row in rows.all():
        try:
            sent = TaskPublicationSendDocument.model_validate(
                (row.external_receipt or {}).get("dispatch")
            )
        except ValueError:
            raise ResourceConflict(
                "Publication physical effect requires controlled reconciliation"
            ) from None
        if (
            row.tenant_id,
            row.task_id,
            row.operation_id,
            row.target_type,
            row.target_id,
            row.request_hash,
            row.attempt_count,
            row.first_run_id,
        ) != (
            request.tenant_id,
            request.task_id,
            sent.operation_id,
            "publication",
            sent.publication_operation_id,
            payload_checksum(sent.model_dump(mode="json")),
            1,
            sent.native.binding.run_id,
        ):
            raise ResourceConflict("Publication physical effect has inconsistent metadata")
        if sent.phase == "write":
            writes += 1
    if writes:
        if writes != 1 or resolutions is None or task is None or run_id is None:
            raise ResourceConflict(
                "Publication write requires controlled reconciliation or manual handling"
            )
        return await resolutions.resolved(session, task, run_id=run_id, reauthorize=reauthorize)
    return None


class SqlTaskAgentControlStore:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        authorization: AuthorizationService,
        artifacts: ArtifactService,
        *,
        approval_cancellation: NativeApprovalCancellationVerifier | None = None,
    ) -> None:
        self._sessions, self._authorization, self._artifacts = sessions, authorization, artifacts
        self._approval_cancellation = SqlTaskAgentApprovalCancellation(approval_cancellation)
        self._publication_recovery = SqlTaskPublicationRecovery(sessions, authorization)

    async def record_result(
        self, payload: RecordTaskResultInput, *, namespace: str, workflow_id: str, run_id: str
    ) -> PrepareTaskActivityResult:
        payload = RecordTaskResultInput.model_validate_json(payload.model_dump_json(), strict=True)
        request = payload.request
        identity = task_delivery_operation_id(request.tenant_id, request.task_id)
        async with self._sessions() as session, session.begin():
            await lock_delivery_operation(session, identity)
            context = await task_control_context(
                session, request, namespace=namespace, workflow_id=workflow_id, run_id=run_id
            )
            operation = await task_delivery_operation(session, context)
            facts = await delivered_facts(session, context, operation)
            if (
                operation is None
                or operation.state != "applied"
                or facts is None
                or (facts.result != payload.result)
            ):
                raise ResourceConflict(
                    "Task result does not match its actual applied Agent delivery"
                )
            await read_delivery_for_result(
                context,
                facts,
                self._artifacts,
                self._authorization,
                request,
                expected_input_digest=await self._current_input_digest(
                    session, context, facts.proof.decision.identity.input_revision
                ),
            )
            result = PrepareTaskActivityResult(
                task_id=context.task.id,
                input_digest=facts.proof.decision.identity.input_digest,
                employee_release_checksum=context.release.checksum,
                input_count=1 + len(context.manifest.sources),
            )
            event_id = f"activity:agent-record:{identity}"
            await capture_result_registration(
                session,
                context,
                payload,
                result,
                input_revision=facts.proof.decision.identity.input_revision,
                source_event_id=event_id,
            )
            await self._event(
                session,
                context,
                request,
                state="result_recorded",
                progress=95,
                event_id=event_id,
            )
            return result

    async def compensate_result(
        self,
        request: TaskWorkflowInput,
        *,
        namespace: str,
        workflow_id: str,
        run_id: str,
        native_activity_id: str | None = None,
    ) -> CompensateTaskResult:
        request = TaskWorkflowInput.model_validate_json(request.model_dump_json(), strict=True)
        identity, compensation_id = (
            task_delivery_operation_id(request.tenant_id, request.task_id),
            _compensation_id(request),
        )
        async with self._sessions() as session, session.begin():
            await lock_delivery_operation(session, identity)
            context = await task_control_context(
                session, request, namespace=namespace, workflow_id=workflow_id, run_id=run_id
            )
            resolution = await require_no_unhandled_publication(
                session,
                request,
                resolutions=self._publication_recovery,
                task=context.task,
                run_id=run_id,
            )
            await self._close_inputs(session, context, request)
            await self._approval_cancellation.close(
                session, context, request, self._cleanup_context(context, request)
            )
            operation = await task_delivery_operation(session, context)
            facts = await delivered_facts(session, context, operation)
            result = CompensateTaskResult(
                task_id=request.task_id,
                original_operation_id=identity,
                compensation_operation_id=compensation_id,
                outcome="manual_handled"
                if resolution is not None
                else "abandoned"
                if facts is not None
                else "no_delivery",
                output_artifact_id=facts.result.output_artifact_id if facts is not None else None,
                evidence_id=facts.result.evidence_id if facts is not None else None,
                publication_resolution=resolution,
            )
            digest = payload_checksum(result.model_dump(mode="json"))
            receipt = await session.scalar(
                select(CompensationReceipt).where(
                    CompensationReceipt.tenant_id == request.tenant_id,
                    CompensationReceipt.compensation_operation_id == compensation_id,
                )
            )
            if receipt is not None:
                if (
                    operation is None
                    or operation.state != "compensated"
                    or (
                        receipt.original_operation_id,
                        receipt.task_id,
                        receipt.action,
                        receipt.request_hash,
                        receipt.result,
                        receipt.result_digest,
                        receipt.performed_by,
                    )
                    != (
                        identity,
                        request.task_id,
                        _ACTION,
                        _compensation_hash(request),
                        "completed",
                        digest,
                        context.actor.id,
                    )
                    or (facts is not None and facts.artifact.status != "disabled")
                ):
                    raise ResourceConflict("Agent compensation receipt cannot be verified")
                await self._record_compensation(session, context, request, result)
                await capture_control_completion(
                    session,
                    context,
                    "compensate",
                    request,
                    operation,
                    result,
                    native_activity_id=native_activity_id,
                )
                return result
            if operation is not None and operation.state not in {
                "claimed",
                "applied",
                "compensation_pending",
            }:
                raise ResourceConflict(
                    "Unknown or unverified Agent delivery requires reconciliation"
                )
            now = datetime.now(UTC)
            if operation is None:
                operation = self._fence(context, "compensated", now)
                session.add(operation)
            if facts is not None:
                if facts.proof.binding.run_generation > context.chain.current_generation:
                    raise ResourceConflict("Agent compensation cannot adopt a future Run delivery")
                if facts.artifact.status not in {"active", "disabled"}:
                    raise ResourceConflict("Agent delivery is not a reversible owned Artifact")
                if facts.artifact.status == "active":
                    facts.artifact.status = "disabled"
                    facts.artifact.version += 1
                    facts.artifact.updated_by = context.actor.id
            operation.state, operation.outcome_verified_at = "compensated", now
            await session.flush()
            session.add(
                CompensationReceipt(
                    tenant_id=request.tenant_id,
                    compensation_operation_id=compensation_id,
                    original_operation_id=identity,
                    task_id=request.task_id,
                    action=_ACTION,
                    request_hash=_compensation_hash(request),
                    result="completed",
                    result_digest=digest,
                    performed_by=context.actor.id,
                    performed_at=now,
                )
            )
            await append_change(
                session,
                context=self._cleanup_context(context, request),
                metadata=MutationMetadata(
                    action="task:agent_delivery_abandoned",
                    idempotency_key=f"task-agent-compensation:{compensation_id}",
                    request_digest=digest,
                    policy_versions=("m3:owned-delivery-compensation-v1",),
                    reason="Temporal-directed abandonment of this Task's own delivery",
                ),
                object_type="task",
                object_id=context.task.id,
                object_version=context.task.version,
                result=result.model_dump(mode="json"),
                before=None,
                organization_id=context.task.organization_id,
                workspace_id=context.task.workspace_id,
            )
            await self._event(
                session,
                context,
                request,
                state="manual_handled" if resolution is not None else "compensated",
                progress=95,
                event_id=f"activity:agent-compensate:{compensation_id}",
                detail=result.outcome,
            )
            await session.flush()
            await self._record_compensation(session, context, request, result)
            await capture_control_completion(
                session,
                context,
                "compensate",
                request,
                operation,
                result,
                native_activity_id=native_activity_id,
            )
            return result

    @staticmethod
    async def _record_compensation(
        session: AsyncSession,
        context: TaskAgentControlContext,
        request: TaskWorkflowInput,
        result: CompensateTaskResult,
    ) -> None:
        document = TaskAgentCompensationEvidence(
            task_request=request,
            completion=result,
            namespace=context.chain.namespace,
            workflow_id=context.chain.workflow_id,
            run_id=context.run.run_id,
            actor_principal_id=context.actor.id,
            recorded_at=datetime.now(UTC),
        )
        row = await session.get(Evidence, document.evidence_id)
        if row is not None:
            original = TaskAgentCompensationEvidence.model_validate(row.verification_details)
            if (
                original.completion != result
                or (
                    original.task_request.tenant_id,
                    original.task_request.task_id,
                    original.namespace,
                    original.workflow_id,
                    original.run_id,
                    original.actor_principal_id,
                )
                != (
                    request.tenant_id,
                    request.task_id,
                    document.namespace,
                    document.workflow_id,
                    document.run_id,
                    document.actor_principal_id,
                )
                or (
                    row.source_kind,
                    row.source,
                    row.checksum,
                    row.verification_status,
                    row.tenant_id,
                    row.organization_id,
                    row.workspace_id,
                    row.actor_id,
                    row.request_id,
                    row.service_or_model_version,
                    row.data_time,
                    row.schema_version,
                )
                != (
                    AGENT_COMPENSATION_KIND,
                    AGENT_COMPENSATION_SOURCE,
                    payload_checksum(original.model_dump(mode="json")),
                    "verified",
                    request.tenant_id,
                    context.task.organization_id,
                    context.task.workspace_id,
                    context.actor.id,
                    str(result.compensation_operation_id),
                    original.profile,
                    original.recorded_at,
                    1,
                )
            ):
                raise ResourceConflict("Agent cleanup has a different protected completion proof")
            return
        session.add(
            Evidence(
                id=document.evidence_id,
                tenant_id=request.tenant_id,
                organization_id=context.task.organization_id,
                workspace_id=context.task.workspace_id,
                source_kind=AGENT_COMPENSATION_KIND,
                source=AGENT_COMPENSATION_SOURCE,
                request_id=str(result.compensation_operation_id),
                service_or_model_version=document.profile,
                data_time=document.recorded_at,
                checksum=payload_checksum(document.model_dump(mode="json")),
                verification_status="verified",
                verification_details=document.model_dump(mode="json"),
                schema_version=1,
                actor_id=context.actor.id,
                correlation_id=request.correlation_id,
                trace_id=request.trace_id,
            )
        )

    @staticmethod
    async def _current_input_digest(
        session: AsyncSession,
        context: TaskAgentControlContext,
        input_revision: int,
    ) -> str:
        task = context.task
        latest = await _latest_revision(session, task)
        if latest is None:
            if input_revision != 1:
                raise ResourceConflict("Agent delivery input revision is unavailable")
            return task.input_digest
        opening = await session.scalar(
            select(InputRequest).where(
                InputRequest.tenant_id == task.tenant_id, InputRequest.id == latest.request_id
            )
        )
        if opening is None or (
            latest.round + 1,
            latest.revision,
            opening.task_id,
            opening.round,
            opening.close_reason,
        ) != (input_revision, 1, task.id, latest.round, "provided"):
            raise ResourceConflict("Agent delivery does not bind the current provided input")
        try:
            schema, values = parse_agent_input_revision(opening.schema, latest.values)
        except ValueError:
            raise ResourceConflict("Agent delivery input facts are invalid") from None
        if (
            (schema.scope.tenant_id, schema.scope.organization_id, schema.scope.workspace_id)
            != (task.tenant_id, task.organization_id, task.workspace_id)
            or schema.task_id != task.id
            or schema.release.object_id != context.release.id
            or schema.release.checksum != context.release.checksum
            or schema.input_revision != latest.round
            or schema.baseline_input_digest != opening.baseline_input_digest
            or latest.submitted_by != opening.assignee_principal_id
            or opening.closed_at is None
            or opening.closed_at > opening.deadline_at
            or latest.input_digest
            != task_agent_revision_digest(task.id, latest.round, schema, values)
        ):
            raise ResourceConflict("Agent delivery input revision checksum differs")
        return latest.input_digest

    async def _close_inputs(
        self, session: AsyncSession, context: TaskAgentControlContext, request: TaskWorkflowInput
    ) -> None:
        # Share the Task row lock with the opening writer and input acceptance.
        # Cancellation revokes owned pending requests; provided/timed-out facts remain.
        await session.scalar(
            select(Task)
            .where(Task.tenant_id == request.tenant_id, Task.id == request.task_id)
            .with_for_update()
        )
        rows = (
            await session.scalars(
                select(InputRequest)
                .where(
                    InputRequest.tenant_id == request.tenant_id,
                    InputRequest.task_id == request.task_id,
                    InputRequest.close_reason.is_(None),
                )
                .with_for_update()
                .limit(7)
            )
        ).all()
        if len(rows) > 6:
            raise ResourceConflict("Agent input cleanup exceeds its original request bound")
        for row in rows:
            descriptor: TaskAgentInputRequestSchema | TaskAgentHandoffInputSchema
            try:
                if row.schema.get("profile") == "gridcrew.task.agent.handoff-input.v1":
                    descriptor = TaskAgentHandoffInputSchema.model_validate(row.schema)
                    await read_handoff_preparation(session, context.task, row)
                else:
                    descriptor = TaskAgentInputRequestSchema.model_validate(row.schema)
            except ValueError:
                raise ResourceConflict("Owned pending input descriptor is invalid") from None
            if (
                descriptor.task_id != context.task.id
                or (
                    descriptor.scope.tenant_id,
                    descriptor.scope.organization_id,
                    descriptor.scope.workspace_id,
                )
                != (context.task.tenant_id, context.task.organization_id, context.task.workspace_id)
                or descriptor.release.object_id != context.release.id
                or descriptor.release.checksum != context.release.checksum
            ):
                raise ResourceConflict("Agent cleanup input does not belong to its fixed Task")
            row.close_reason, row.closed_at = "cancelled", datetime.now(UTC)
            summary = {
                "input_request_id": str(row.id),
                "round": row.round,
                "close_reason": "cancelled",
                "baseline_input_digest": row.baseline_input_digest,
            }
            digest = payload_checksum(summary)
            await append_change(
                session,
                context=self._cleanup_context(context, request),
                metadata=MutationMetadata(
                    action="task:input_cancelled",
                    idempotency_key=f"task-agent-input-cancel:{row.id}",
                    request_digest=digest,
                    policy_versions=("m3:owned-input-compensation-v1",),
                    reason="Temporal-directed closure of owned pending input",
                ),
                object_type="input_request",
                object_id=row.id,
                object_version=row.round,
                result=summary,
                before=None,
                organization_id=context.task.organization_id,
                workspace_id=context.task.workspace_id,
            )

    async def mark_pending(
        self,
        request: TaskWorkflowInput,
        *,
        namespace: str,
        workflow_id: str,
        run_id: str,
        native_activity_id: str | None = None,
    ) -> None:
        request = TaskWorkflowInput.model_validate_json(request.model_dump_json(), strict=True)
        identity = task_delivery_operation_id(request.tenant_id, request.task_id)
        async with self._sessions() as session, session.begin():
            await lock_delivery_operation(session, identity)
            context = await task_control_context(
                session, request, namespace=namespace, workflow_id=workflow_id, run_id=run_id
            )
            operation = await task_delivery_operation(session, context)
            if operation is None:
                operation = self._fence(context, "compensation_pending", None)
                session.add(operation)
            elif operation.state == "compensated":
                # A stale failed Activity cannot downgrade already recorded cleanup.
                receipt = await session.scalar(
                    select(CompensationReceipt).where(
                        CompensationReceipt.tenant_id == request.tenant_id,
                        CompensationReceipt.compensation_operation_id == _compensation_id(request),
                    )
                )
                facts = await delivered_facts(session, context, operation)
                resolution = await require_no_unhandled_publication(
                    session,
                    request,
                    resolutions=self._publication_recovery,
                    task=context.task,
                    run_id=run_id,
                    reauthorize=False,
                )
                result = CompensateTaskResult(
                    task_id=request.task_id,
                    original_operation_id=identity,
                    compensation_operation_id=_compensation_id(request),
                    outcome="manual_handled"
                    if resolution is not None
                    else "abandoned"
                    if facts is not None
                    else "no_delivery",
                    output_artifact_id=facts.result.output_artifact_id
                    if facts is not None
                    else None,
                    evidence_id=facts.result.evidence_id if facts is not None else None,
                    publication_resolution=resolution,
                )
                if (
                    receipt is None
                    or (
                        receipt.original_operation_id,
                        receipt.task_id,
                        receipt.action,
                        receipt.request_hash,
                        receipt.result,
                        receipt.result_digest,
                        receipt.performed_by,
                    )
                    != (
                        identity,
                        request.task_id,
                        _ACTION,
                        _compensation_hash(request),
                        "completed",
                        payload_checksum(result.model_dump(mode="json")),
                        context.actor.id,
                    )
                    or (facts is not None and facts.artifact.status != "disabled")
                ):
                    raise ResourceConflict("Completed Agent cleanup has no valid receipt")
                await capture_control_completion(
                    session,
                    context,
                    "pending",
                    request,
                    operation,
                    None,
                    native_activity_id=native_activity_id,
                )
                return
            elif operation.state in {"claimed", "applied"}:
                present = operation.external_receipt is not None
                verified = operation.external_receipt is not None and (
                    operation.result_digest == payload_checksum(operation.external_receipt)
                )
                operation.state = (
                    "compensation_pending"
                    if (operation.state == "applied" and verified)
                    or (operation.state == "claimed" and not present)
                    else "outcome_unknown"
                )
            await self._event(
                session,
                context,
                request,
                state="compensation_pending",
                progress=90,
                event_id=f"activity:agent-pending:{identity}:{run_id}:{request.projection_sequence}",
                detail="compensation_activity_failed",
            )
            await session.flush()
            await capture_control_completion(
                session,
                context,
                "pending",
                request,
                operation,
                None,
                native_activity_id=native_activity_id,
            )

    @staticmethod
    def _fence(
        context: TaskAgentControlContext, state: str, verified_at: datetime | None
    ) -> ActivityOperation:
        task, chain = context.task, context.chain
        return ActivityOperation(
            tenant_id=task.tenant_id,
            operation_id=task_delivery_operation_id(task.tenant_id, task.id),
            task_id=task.id,
            operation_type="agent_delivery",
            target_type="task",
            target_id=task.id,
            request_hash=task_delivery_request_hash(task.tenant_id, task.id, chain.workflow_id),
            state=state,
            first_run_id=context.run.run_id,
            attempt_count=0,
            outcome_verified_at=verified_at,
        )

    @staticmethod
    def _cleanup_context(
        context: TaskAgentControlContext, request: TaskWorkflowInput
    ) -> ActorContext:
        return ActorContext(
            principal_id=context.actor.id,
            actor_type=ActorType(context.actor.actor_type),
            authentication_method=AuthenticationMethod.TRUSTED_SYSTEM,
            tenant_id=context.task.tenant_id,
            membership_id=context.membership.id,
            policy_versions=("m3:owned-delivery-compensation-v1",),
            correlation_id=request.correlation_id,
            trace_id=request.trace_id,
        )

    @staticmethod
    async def _event(
        session: AsyncSession,
        context: TaskAgentControlContext,
        request: TaskWorkflowInput,
        *,
        state: str,
        progress: int,
        event_id: str,
        detail: str | None = None,
    ) -> None:
        await _append_execution_event(
            session,
            tenant_id=context.task.tenant_id,
            task_id=context.task.id,
            namespace=context.chain.namespace,
            workflow_id=context.chain.workflow_id,
            run_id=context.run.run_id,
            state=state,
            progress=progress,
            source="workflow_activity",
            source_event_id=event_id,
            observed_at=datetime.now(UTC),
            actor_id=context.actor.id,
            correlation_id=request.correlation_id,
            trace_id=request.trace_id,
            detail_code=detail,
            run_sequence=request.projection_sequence,
        )
