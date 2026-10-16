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
from gridcrew_application.task_delivery import (
    task_delivery_operation_id,
    task_delivery_request_hash,
)
from gridcrew_contracts import (
    CompensateTaskResult,
    PrepareTaskActivityResult,
    RecordTaskResultInput,
    TaskWorkflowInput,
)
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.change_log import append_change
from gridcrew_persistence.dispatch import _append_execution_event
from gridcrew_persistence.models import ActivityOperation, CompensationReceipt
from gridcrew_persistence.task_agent_control_facts import (
    TaskAgentControlContext,
    delivered_facts,
    read_delivery_for_result,
    task_control_context,
    task_delivery_operation,
)
from gridcrew_persistence.task_agent_delivery_publication import lock_delivery_operation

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


class SqlTaskAgentControlStore:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        authorization: AuthorizationService,
        artifacts: ArtifactService,
    ) -> None:
        self._sessions, self._authorization, self._artifacts = sessions, authorization, artifacts

    async def record_result(
        self, payload: RecordTaskResultInput, *, namespace: str, workflow_id: str, run_id: str
    ) -> PrepareTaskActivityResult:
        request = TaskWorkflowInput.model_validate_json(
            payload.request.model_dump_json(), strict=True
        )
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
                context, facts, self._artifacts, self._authorization, request
            )
            await self._event(
                session,
                context,
                request,
                state="result_recorded",
                progress=95,
                event_id=f"activity:agent-record:{identity}",
            )
            manifest = context.manifest
            return PrepareTaskActivityResult(
                task_id=context.task.id,
                input_digest=(
                    request.continuation.input_digest
                    if request.continuation is not None
                    else context.task.input_digest
                ),
                employee_release_checksum=context.release.checksum,
                input_count=1 + len(manifest.sources),
            )

    async def compensate_result(
        self, request: TaskWorkflowInput, *, namespace: str, workflow_id: str, run_id: str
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
            operation = await task_delivery_operation(session, context)
            facts = await delivered_facts(session, context, operation)
            result = CompensateTaskResult(
                task_id=request.task_id,
                original_operation_id=identity,
                compensation_operation_id=compensation_id,
                outcome="abandoned" if facts is not None else "no_delivery",
                output_artifact_id=facts.result.output_artifact_id if facts is not None else None,
                evidence_id=facts.result.evidence_id if facts is not None else None,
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
                state="compensated",
                progress=95,
                event_id=f"activity:agent-compensate:{compensation_id}",
                detail=result.outcome,
            )
            await session.flush()
            return result

    async def mark_pending(
        self, request: TaskWorkflowInput, *, namespace: str, workflow_id: str, run_id: str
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
                result = CompensateTaskResult(
                    task_id=request.task_id,
                    original_operation_id=identity,
                    compensation_operation_id=_compensation_id(request),
                    outcome="abandoned" if facts is not None else "no_delivery",
                    output_artifact_id=facts.result.output_artifact_id
                    if facts is not None
                    else None,
                    evidence_id=facts.result.evidence_id if facts is not None else None,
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
