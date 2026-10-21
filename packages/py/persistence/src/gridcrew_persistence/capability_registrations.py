"""Native-source/current-IAM registration, with original operation and audit atomically.

These are immutable intents, not attempts, completed calls, receipts or execution permits.
No model/provider/Tool I/O, dependency-output materialization or Task transition occurs.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import cast
from uuid import UUID, uuid5

from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationService,
    IdempotencyConflict,
    InvalidMutation,
    MutationMetadata,
    ResourceAttributes,
    ResourceScope,
)
from gridcrew_application.capability_identity import (
    capability_operation_id,
    capability_request_hash,
)
from gridcrew_application.policy import Action
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.task_agent import TaskAgentStepRequest
from gridcrew_domain import ActorType
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.capability_models import SkillRun, ToolCall
from gridcrew_persistence.change_log import append_change
from gridcrew_persistence.formal_task_sources import (
    require_current_formal_task,
    require_formal_requester,
)
from gridcrew_persistence.models import ActivityOperation, Principal, Task, WorkflowExecutionChain
from gridcrew_persistence.task_agent_steps import SqlTaskAgentStepReader


@dataclass(frozen=True, slots=True)
class CapabilityRegistration:
    kind: str
    id: UUID
    operation_id: UUID
    request_hash: str


class SqlCapabilityRegistrations:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        source: SqlTaskAgentStepReader,
        authorization: AuthorizationService,
    ) -> None:
        self._sessions, self._source, self._authorization = sessions, source, authorization

    async def _authorize(
        self, session: AsyncSession, request: TaskAgentStepRequest
    ) -> ActorContext:
        c = request.decision.inputs.context
        task = await session.scalar(
            select(Task).where(Task.tenant_id == c.scope.tenant_id, Task.id == c.owner_id)
        )
        if task is None or (task.organization_id, task.workspace_id, task.employee_release_id) != (
            c.scope.organization_id,
            c.scope.workspace_id,
            c.release.object_id,
        ):
            raise InvalidMutation("Capability registration needs its concrete scoped Task")
        actor = await session.get(Principal, c.actor_principal_id)
        if (
            actor is None
            or actor.actor_type not in {"service", "digital_employee"}
            or actor.status != "active"
        ):
            raise AuthorizationDenied("Capability registration actor is unavailable")
        formal = (
            isinstance(task.input_manifest, dict) and task.input_manifest.get("purpose") == "formal"
        )
        if formal:
            if c.purpose != "formal":
                raise InvalidMutation("Formal Task cannot borrow another capability purpose")
            binding = await require_current_formal_task(session, task)
            if binding.execution_principal_id != actor.id:
                raise AuthorizationDenied("Formal capability call has another execution principal")
            await require_formal_requester(
                session, task, self._authorization, str(c.correlation_id), c.correlation_id.hex
            )
        elif c.purpose == "formal":
            raise InvalidMutation("Formal capability purpose has no original formal Task")
        context, decision = await self._authorization.authorize(
            principal_id=actor.id,
            actor_type=ActorType(actor.actor_type),
            authentication_method=AuthenticationMethod.TRUSTED_SYSTEM,
            tenant_id=task.tenant_id,
            request=AuthorizationRequest(
                Action.EXECUTION_OPERATE.value,
                "task",
                task.id,
                ResourceScope(task.tenant_id, task.organization_id, task.workspace_id),
            ),
            resource=ResourceAttributes(task.owner_principal_id),
            source_fingerprint=f"capability-registration:{capability_operation_id(request)}",
            correlation_id=str(c.correlation_id),
            trace_id=c.correlation_id.hex,
        )
        if (
            context is None
            or not decision.allowed
            or (context.tenant_id, context.principal_id) != (task.tenant_id, actor.id)
        ):
            raise AuthorizationDenied("Current scoped execution permission is required")
        return context

    async def register(self, request: TaskAgentStepRequest) -> CapabilityRegistration:
        request = TaskAgentStepRequest.model_validate(request.model_dump())
        raw = assembly_bytes(request.model_dump(mode="json"))
        if len(raw) > 65536:
            raise InvalidMutation("Capability registration exceeds its bounded snapshot")
        # Refusal must precede the source reader's object-storage reads as well.
        async with self._sessions() as preflight:
            await self._authorize(preflight, request)
        await self._source.read(request)
        c, ref = request.decision.inputs.context, request.step.capability
        operation_id, digest = capability_operation_id(request), capability_request_hash(request)
        kind = "skill_run" if ref.kind == "skill" else "tool_call"
        model = SkillRun if ref.kind == "skill" else ToolCall
        identity = uuid5(operation_id, "registration")
        candidate = request.decision.cognition.decision
        assert candidate is not None
        if c.scope.organization_id is None or c.scope.workspace_id is None:
            raise InvalidMutation("Capability registration requires an organization and workspace")
        async with self._sessions() as session, session.begin():
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": f"capability-registration:{c.scope.tenant_id}:{operation_id}"},
            )
            context = await self._authorize(session, request)
            operation = await session.scalar(
                select(ActivityOperation)
                .where(
                    ActivityOperation.tenant_id == c.scope.tenant_id,
                    ActivityOperation.operation_id == operation_id,
                )
                .with_for_update()
            )
            existing = cast(
                SkillRun | ToolCall | None,
                await session.scalar(
                    select(model).where(
                        model.tenant_id == c.scope.tenant_id,
                        model.operation_id == operation_id,
                    )
                ),
            )
            if existing is not None:
                if operation is None or (
                    existing.id,
                    existing.request_hash,
                    existing.snapshot,
                    existing.task_id,
                    existing.release_id,
                    existing.organization_id,
                    existing.workspace_id,
                    existing.decision_evidence_id,
                    existing.capability_id,
                    existing.capability_version,
                    existing.created_by,
                    operation.task_id,
                    operation.operation_type,
                    operation.target_type,
                    operation.target_id,
                    operation.request_hash,
                ) != (
                    identity,
                    digest,
                    request.model_dump(mode="json"),
                    c.owner_id,
                    c.release.object_id,
                    c.scope.organization_id,
                    c.scope.workspace_id,
                    candidate.evidence_id,
                    ref.object_id,
                    ref.version,
                    context.principal_id,
                    c.owner_id,
                    kind,
                    ref.kind,
                    ref.object_id,
                    digest,
                ):
                    raise IdempotencyConflict("Original capability registration differs")
                await self._source.read(request)
                await self._authorize(session, request)
                return CapabilityRegistration(kind, identity, operation_id, digest)
            if operation is not None:
                raise IdempotencyConflict("Capability operation has no matching registration")
            chain = await session.get(WorkflowExecutionChain, (c.scope.tenant_id, c.owner_id))
            if chain is None or chain.current_generation != c.run_generation:
                raise InvalidMutation("Capability operation needs its current native execution")
            await self._source.read(request)
            context = await self._authorize(session, request)
            session.add(
                ActivityOperation(
                    tenant_id=c.scope.tenant_id,
                    operation_id=operation_id,
                    task_id=c.owner_id,
                    operation_type=kind,
                    target_type=ref.kind,
                    target_id=ref.object_id,
                    request_hash=digest,
                    state="claimed",
                    first_run_id=chain.current_run_id,
                    attempt_count=0,
                )
            )
            await session.flush()
            session.add(
                model(
                    id=identity,
                    tenant_id=c.scope.tenant_id,
                    task_id=c.owner_id,
                    release_id=c.release.object_id,
                    organization_id=c.scope.organization_id,
                    workspace_id=c.scope.workspace_id,
                    operation_id=operation_id,
                    decision_evidence_id=candidate.evidence_id,
                    capability_id=ref.object_id,
                    capability_version=ref.version,
                    request_hash=digest,
                    snapshot=request.model_dump(mode="json"),
                    created_by=context.principal_id,
                    created_at=datetime.now(UTC),
                )
            )
            await append_change(
                session,
                context=context,
                metadata=MutationMetadata(
                    action=kind + ":registered",
                    idempotency_key=f"capability-register:{operation_id}",
                    request_digest=digest,
                    policy_versions=context.policy_versions,
                ),
                object_type=kind,
                object_id=identity,
                object_version=1,
                result={
                    "id": str(identity),
                    "operation_id": str(operation_id),
                    "request_hash": digest,
                },
                before=None,
                organization_id=c.scope.organization_id,
                workspace_id=c.scope.workspace_id,
            )
        return CapabilityRegistration(kind, identity, operation_id, digest)
