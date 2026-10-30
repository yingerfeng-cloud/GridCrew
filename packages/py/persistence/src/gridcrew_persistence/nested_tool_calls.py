"""Register a real Skill-owned Tool intent; no fabricated top-level step or tool I/O."""

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid5

from gridcrew_application import IdempotencyConflict, InvalidMutation, MutationMetadata
from gridcrew_application.agent_decisions import AgentCapabilityContract
from gridcrew_application.capability_identity import (
    capability_operation_id,
    capability_request_hash,
    nested_tool_operation_id,
    nested_tool_request_hash,
)
from gridcrew_application.model_execution import NativeTaskAgentAttemptVerifier
from gridcrew_application.nested_tools import NestedToolResolver
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot, assembly_bytes
from gridcrew_contracts.task_agent import (
    TaskAgentNativeAttempt,
    TaskAgentNestedToolRequest,
    task_step_request_checksum,
)
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.capability_attempt_models import SkillAttempt
from gridcrew_persistence.capability_models import SkillRun, ToolCall
from gridcrew_persistence.capability_registrations import (
    CapabilityRegistration,
    SqlCapabilityRegistrations,
)
from gridcrew_persistence.change_log import append_change
from gridcrew_persistence.model_execution import _binding
from gridcrew_persistence.models import ActivityOperation, EmployeeRelease, Task
from gridcrew_persistence.task_agent_steps import TaskAgentStepSourceRead


@dataclass(frozen=True, slots=True)
class CheckedNestedTool:
    contract: AgentCapabilityContract
    parent_run_id: UUID
    parent_attempt_id: UUID
    native: TaskAgentNativeAttempt


class SqlNestedToolCalls:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        registrations: SqlCapabilityRegistrations,
        native: NativeTaskAgentAttemptVerifier,
        resolver: NestedToolResolver,
    ) -> None:
        self._sessions, self._registrations, self._native, self._resolver = (
            sessions,
            registrations,
            native,
            resolver,
        )

    async def current(
        self,
        session: AsyncSession,
        request: TaskAgentNestedToolRequest,
        *,
        _source: TaskAgentStepSourceRead | None = None,
    ) -> CheckedNestedTool:
        request = TaskAgentNestedToolRequest.model_validate(request.model_dump())
        parent = request.parent
        c = parent.decision.inputs.context
        actor = await self._registrations._authorize(session, parent)
        source = await (_source or self._registrations._source.read)(parent)
        release = await session.scalar(
            select(EmployeeRelease).where(
                EmployeeRelease.tenant_id == c.scope.tenant_id,
                EmployeeRelease.id == c.release.object_id,
            )
        )
        if release is None:
            raise InvalidMutation("Nested Tool has no actual release")
        snapshot = AssembledReleaseSnapshot.model_validate(release.snapshot)
        contract = self._resolver.resolve(request, source.decision, snapshot)
        operation_id = capability_operation_id(parent)
        identity = uuid5(operation_id, "registration")
        root = await session.scalar(
            select(SkillRun).where(SkillRun.tenant_id == c.scope.tenant_id, SkillRun.id == identity)
        )
        operation = await session.scalar(
            select(ActivityOperation).where(
                ActivityOperation.tenant_id == c.scope.tenant_id,
                ActivityOperation.operation_id == operation_id,
            )
        )
        candidate = parent.decision.cognition.decision
        assert candidate is not None
        if (
            root is None
            or operation is None
            or (
                root.request_hash,
                root.snapshot,
                root.task_id,
                root.release_id,
                root.organization_id,
                root.workspace_id,
                root.decision_evidence_id,
                root.created_by,
                root.capability_id,
                root.capability_version,
                root.operation_id,
                operation.task_id,
                operation.operation_type,
                operation.target_type,
                operation.target_id,
                operation.request_hash,
                operation.state,
            )
            != (
                capability_request_hash(parent),
                parent.model_dump(mode="json"),
                c.owner_id,
                c.release.object_id,
                c.scope.organization_id,
                c.scope.workspace_id,
                candidate.evidence_id,
                actor.principal_id,
                parent.step.capability.object_id,
                parent.step.capability.version,
                operation_id,
                c.owner_id,
                "skill_run",
                "skill",
                parent.step.capability.object_id,
                capability_request_hash(parent),
                "claimed",
            )
        ):
            raise InvalidMutation("Nested Tool needs its actual pending Skill registration")
        task = await session.scalar(
            select(Task).where(Task.tenant_id == c.scope.tenant_id, Task.id == c.owner_id)
        )
        if task is None:
            raise InvalidMutation("Nested Tool requires its Task")
        binding = await _binding(session, task, parent.decision.inputs, "reuse")
        native = await self._native.native_attempt(binding, parent)
        native = TaskAgentNativeAttempt.model_validate(native.model_dump())
        if native.binding != binding or native.request_checksum != task_step_request_checksum(
            parent
        ):
            raise InvalidMutation("Nested parent differs from its current native step")
        checksum = payload_checksum(native.model_dump(mode="json"))
        attempt_id = uuid5(identity, checksum)
        attempt = await session.scalar(
            select(SkillAttempt).where(
                SkillAttempt.tenant_id == c.scope.tenant_id, SkillAttempt.id == attempt_id
            )
        )
        if (
            attempt is None
            or (
                attempt.registration_id,
                attempt.task_id,
                attempt.snapshot,
                attempt.checksum,
                attempt.admitted_by,
                attempt.run_generation,
                attempt.namespace,
                attempt.workflow_id,
                attempt.native_run_id,
                attempt.native_activity_id,
                attempt.native_attempt,
            )
            != (
                identity,
                c.owner_id,
                native.model_dump(mode="json"),
                checksum,
                actor.principal_id,
                binding.run_generation,
                binding.namespace,
                binding.workflow_id,
                binding.run_id,
                native.activity_id,
                native.attempt,
            )
            or not 1 <= attempt.number <= operation.attempt_count <= 3
        ):
            raise InvalidMutation("Nested Tool requires its current admitted Skill attempt")
        return CheckedNestedTool(contract, identity, attempt_id, native)

    async def register(self, request: TaskAgentNestedToolRequest) -> CapabilityRegistration:
        request = TaskAgentNestedToolRequest.model_validate(request.model_dump())
        if len(assembly_bytes(request.model_dump(mode="json"))) > 65536:
            raise InvalidMutation("Nested Tool snapshot exceeds its bound")
        c = request.parent.decision.inputs.context
        operation_id, digest = nested_tool_operation_id(request), nested_tool_request_hash(request)
        identity = uuid5(operation_id, "registration")
        candidate = request.parent.decision.cognition.decision
        assert candidate is not None
        async with self._sessions() as session, session.begin():
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": f"capability-attempt-task:{c.scope.tenant_id}:{c.owner_id}"},
            )
            checked = await self.current(session, request)
            root = await session.scalar(
                select(ToolCall).where(
                    ToolCall.tenant_id == c.scope.tenant_id, ToolCall.id == identity
                )
            )
            op = await session.scalar(
                select(ActivityOperation)
                .where(
                    ActivityOperation.tenant_id == c.scope.tenant_id,
                    ActivityOperation.operation_id == operation_id,
                )
                .with_for_update()
            )
            checked_again = await self.current(session, request)
            if checked_again != checked:
                raise InvalidMutation("Nested Tool parent changed during registration")
            actor = await self._registrations._authorize(session, request.parent)
            if root is not None:
                if op is None or (
                    root.request_hash,
                    root.snapshot,
                    root.parent_skill_run_id,
                    root.tool_slot,
                    root.native_request_hash,
                    root.task_id,
                    root.release_id,
                    root.organization_id,
                    root.workspace_id,
                    root.capability_id,
                    root.capability_version,
                    root.created_by,
                    root.decision_evidence_id,
                    root.operation_id,
                    op.task_id,
                    op.operation_type,
                    op.target_type,
                    op.target_id,
                    op.request_hash,
                ) != (
                    digest,
                    request.model_dump(mode="json"),
                    checked.parent_run_id,
                    checked.contract.binding.binding_id,
                    checked.native.request_checksum,
                    c.owner_id,
                    c.release.object_id,
                    c.scope.organization_id,
                    c.scope.workspace_id,
                    request.tool.object_id,
                    request.tool.version,
                    actor.principal_id,
                    candidate.evidence_id,
                    operation_id,
                    c.owner_id,
                    "tool_call",
                    "tool",
                    request.tool.object_id,
                    digest,
                ):
                    raise IdempotencyConflict("Original nested Tool registration differs")
                return CapabilityRegistration("tool_call", identity, operation_id, digest)
            if op is not None:
                raise IdempotencyConflict("Nested Tool operation has no matching record")
            session.add(
                ActivityOperation(
                    tenant_id=c.scope.tenant_id,
                    operation_id=operation_id,
                    task_id=c.owner_id,
                    operation_type="tool_call",
                    target_type="tool",
                    target_id=request.tool.object_id,
                    request_hash=digest,
                    state="claimed",
                    first_run_id=checked.native.binding.run_id,
                    attempt_count=0,
                )
            )
            await session.flush()
            session.add(
                ToolCall(
                    id=identity,
                    tenant_id=c.scope.tenant_id,
                    task_id=c.owner_id,
                    release_id=c.release.object_id,
                    organization_id=c.scope.organization_id,
                    workspace_id=c.scope.workspace_id,
                    operation_id=operation_id,
                    decision_evidence_id=candidate.evidence_id,
                    capability_id=request.tool.object_id,
                    capability_version=request.tool.version,
                    request_hash=digest,
                    snapshot=request.model_dump(mode="json"),
                    created_by=actor.principal_id,
                    created_at=datetime.now(UTC),
                    parent_skill_run_id=checked.parent_run_id,
                    tool_slot=checked.contract.binding.binding_id,
                    native_request_hash=checked.native.request_checksum,
                )
            )
            await append_change(
                session,
                context=actor,
                metadata=MutationMetadata(
                    action="tool_call:nested_registered",
                    idempotency_key=f"capability-register:{operation_id}",
                    request_digest=digest,
                    policy_versions=actor.policy_versions,
                ),
                object_type="tool_call",
                object_id=identity,
                object_version=1,
                result={
                    "id": str(identity),
                    "operation_id": str(operation_id),
                    "parent_skill_run_id": str(checked.parent_run_id),
                },
                before=None,
                organization_id=c.scope.organization_id,
                workspace_id=c.scope.workspace_id,
            )
        return CapabilityRegistration("tool_call", identity, operation_id, digest)
