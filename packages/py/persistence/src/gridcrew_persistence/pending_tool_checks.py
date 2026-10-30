"""Shared pending Tool admission/native-source checks; no dispatch or I/O authorization alone."""

from uuid import UUID, uuid5

from gridcrew_application import IdempotencyConflict, InvalidMutation
from gridcrew_application.capability_identity import (
    capability_operation_id,
    capability_request_hash,
    nested_tool_operation_id,
    nested_tool_request_hash,
)
from gridcrew_application.model_execution import NativeTaskAgentAttemptVerifier
from gridcrew_application.task_file_tools import FileToolRequest
from gridcrew_contracts.task_agent import (
    TaskAgentNativeAttempt,
    TaskAgentNestedToolRequest,
    TaskAgentStepRequest,
    task_step_request_checksum,
)
from gridcrew_domain.assembly import payload_checksum
from gridcrew_domain.registry import DeploymentBinding
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.capability_attempt_models import SkillAttempt, ToolCallAttempt
from gridcrew_persistence.capability_attempts import CapabilityAttemptAdmission
from gridcrew_persistence.capability_call_checks import (
    CheckedCapabilityCall,
    SqlCapabilityCallChecks,
)
from gridcrew_persistence.capability_models import SkillRun, ToolCall
from gridcrew_persistence.model_execution import _binding
from gridcrew_persistence.models import ActivityOperation, Task
from gridcrew_persistence.task_agent_steps import TaskAgentStepSourceRead


def tool_request_identity(request: FileToolRequest) -> tuple[TaskAgentStepRequest, UUID, str]:
    if isinstance(request, TaskAgentNestedToolRequest):
        return request.parent, nested_tool_operation_id(request), nested_tool_request_hash(request)
    return request, capability_operation_id(request), capability_request_hash(request)


class SqlPendingToolChecks:
    _checks: SqlCapabilityCallChecks
    _native: NativeTaskAgentAttemptVerifier
    _binding: DeploymentBinding

    async def _refresh(
        self, session: AsyncSession, request: FileToolRequest, checked: CheckedCapabilityCall
    ) -> CheckedCapabilityCall:
        raise NotImplementedError

    async def _current(
        self,
        session: AsyncSession,
        request: FileToolRequest,
        admitted: CapabilityAttemptAdmission,
        checked: CheckedCapabilityCall,
        *,
        _source: TaskAgentStepSourceRead | None = None,
    ) -> TaskAgentNativeAttempt:
        native = await self._pending_native(
            session, request, admitted, checked.context.principal_id, _source=_source
        )
        # Source/native probes can suspend. Refresh actual resources and the final IAM snapshot.
        last = await self._refresh(session, request, checked)
        if last != checked:
            raise InvalidMutation("Tool dispatch parameters or current permissions changed")
        return native

    async def _pending_native(
        self,
        session: AsyncSession,
        request: FileToolRequest,
        admitted: CapabilityAttemptAdmission,
        principal_id: UUID,
        *,
        _source: TaskAgentStepSourceRead | None = None,
    ) -> TaskAgentNativeAttempt:
        """Verify pending facts and native identity; never return an I/O permission.

        Callers must perform complete current call/resource authorization after
        these reads. The principal is compared to persisted admission facts only.
        """
        parent, operation_id, digest = tool_request_identity(request)
        c = parent.decision.inputs.context
        root = await session.scalar(
            select(ToolCall).where(
                ToolCall.tenant_id == c.scope.tenant_id, ToolCall.id == admitted.registration_id
            )
        )
        operation = await session.scalar(
            select(ActivityOperation)
            .where(
                ActivityOperation.tenant_id == c.scope.tenant_id,
                ActivityOperation.operation_id == operation_id,
            )
            .with_for_update()
        )
        row = await session.scalar(
            select(ToolCallAttempt).where(
                ToolCallAttempt.tenant_id == c.scope.tenant_id,
                ToolCallAttempt.id == admitted.attempt_id,
            )
        )
        if (
            root is None
            or operation is None
            or row is None
            or (
                root.id,
                root.operation_id,
                root.request_hash,
                root.snapshot,
                root.task_id,
                root.created_by,
                row.registration_id,
                row.task_id,
                row.number,
                row.admitted_by,
                operation.state,
                operation.attempt_count,
            )
            != (
                uuid5(operation_id, "registration"),
                operation_id,
                digest,
                request.model_dump(mode="json"),
                c.owner_id,
                principal_id,
                admitted.registration_id,
                c.owner_id,
                admitted.number,
                principal_id,
                "claimed",
                admitted.number,
            )
        ):
            raise IdempotencyConflict("Tool dispatch lost its current original pending admission")
        await (_source or self._checks._registrations._source.read)(parent)
        task = await session.scalar(
            select(Task).where(Task.tenant_id == c.scope.tenant_id, Task.id == c.owner_id)
        )
        if task is None:
            raise InvalidMutation("Tool dispatch requires its concrete Task")
        binding = await _binding(session, task, parent.decision.inputs, "reuse")
        native = TaskAgentNativeAttempt.model_validate(
            (await self._native.native_attempt(binding, parent)).model_dump()
        )
        native_checksum = payload_checksum(native.model_dump(mode="json"))
        if (
            native.binding != binding
            or native.request_checksum != task_step_request_checksum(parent)
            or row.snapshot != native.model_dump(mode="json")
            or row.checksum != native_checksum
            or row.id != uuid5(root.id, native_checksum)
            or (
                row.namespace,
                row.workflow_id,
                row.native_run_id,
                row.run_generation,
                row.native_activity_id,
                row.native_attempt,
            )
            != (
                binding.namespace,
                binding.workflow_id,
                binding.run_id,
                binding.run_generation,
                native.activity_id,
                native.attempt,
            )
        ):
            raise IdempotencyConflict("Tool dispatch native attempt differs from its admission")
        if isinstance(request, TaskAgentNestedToolRequest):
            nested = await self._checks._nested.current(session, request, _source=_source)
            if (
                root.parent_skill_run_id,
                root.tool_slot,
                root.native_request_hash,
                row.parent_skill_attempt_id,
            ) != (
                nested.parent_run_id,
                self._binding.binding_id,
                native.request_checksum,
                nested.parent_attempt_id,
            ):
                raise IdempotencyConflict("Tool dispatch lost its exact admitted Skill parent")
        elif (
            root.parent_skill_run_id,
            root.tool_slot,
            root.native_request_hash,
            row.parent_skill_attempt_id,
        ) != (None, None, None, None):
            raise IdempotencyConflict("Direct Tool dispatch cannot impersonate a nested Tool")
        return native

    async def _recorded_sources(
        self,
        session: AsyncSession,
        request: FileToolRequest,
        registration_id: UUID,
        attempt_id: UUID,
        native: TaskAgentNativeAttempt,
    ) -> None:
        parent, operation_id, digest = tool_request_identity(request)
        c = parent.decision.inputs.context
        ref = (
            request.tool
            if isinstance(request, TaskAgentNestedToolRequest)
            else request.step.capability
        )
        root = await session.scalar(
            select(ToolCall).where(
                ToolCall.tenant_id == c.scope.tenant_id, ToolCall.id == registration_id
            )
        )
        attempt = await session.scalar(
            select(ToolCallAttempt).where(
                ToolCallAttempt.tenant_id == c.scope.tenant_id,
                ToolCallAttempt.id == attempt_id,
            )
        )
        checksum = payload_checksum(native.model_dump(mode="json"))
        candidate = parent.decision.cognition.decision
        if (
            root is None
            or attempt is None
            or candidate is None
            or (
                root.id,
                root.operation_id,
                root.snapshot,
                root.request_hash,
                root.task_id,
                root.release_id,
                root.organization_id,
                root.workspace_id,
                root.capability_id,
                root.capability_version,
                root.created_by,
                root.decision_evidence_id,
                attempt.id,
                attempt.registration_id,
                attempt.task_id,
                attempt.admitted_by,
                attempt.snapshot,
                attempt.checksum,
                attempt.namespace,
                attempt.workflow_id,
                attempt.native_run_id,
                attempt.run_generation,
                attempt.native_activity_id,
                attempt.native_attempt,
                native.request_checksum,
            )
            != (
                uuid5(operation_id, "registration"),
                operation_id,
                request.model_dump(mode="json"),
                digest,
                c.owner_id,
                c.release.object_id,
                c.scope.organization_id,
                c.scope.workspace_id,
                ref.object_id,
                ref.version,
                c.actor_principal_id,
                candidate.evidence_id,
                uuid5(registration_id, checksum),
                registration_id,
                c.owner_id,
                c.actor_principal_id,
                native.model_dump(mode="json"),
                checksum,
                native.binding.namespace,
                native.binding.workflow_id,
                native.binding.run_id,
                native.binding.run_generation,
                native.activity_id,
                native.attempt,
                task_step_request_checksum(parent),
            )
        ):
            raise IdempotencyConflict("Recorded Tool dispatch lost its immutable original attempt")
        operation = await session.scalar(
            select(ActivityOperation).where(
                ActivityOperation.tenant_id == c.scope.tenant_id,
                ActivityOperation.operation_id == operation_id,
            )
        )
        if (
            operation is None
            or (
                operation.task_id,
                operation.operation_type,
                operation.target_type,
                operation.target_id,
                operation.request_hash,
            )
            != (c.owner_id, "tool_call", "tool", ref.object_id, digest)
            or not 1 <= attempt.number <= operation.attempt_count <= 3
        ):
            raise IdempotencyConflict("Recorded Tool dispatch operation differs")
        # The insertion guard owns exact nested parent identity; recheck that same immutable graph.
        if isinstance(request, TaskAgentNestedToolRequest):
            parent_id = uuid5(capability_operation_id(parent), "registration")
            parent_root = await session.scalar(
                select(SkillRun).where(
                    SkillRun.tenant_id == c.scope.tenant_id, SkillRun.id == parent_id
                )
            )
            parent_attempt_id = uuid5(parent_id, checksum)
            parent_attempt = await session.scalar(
                select(SkillAttempt).where(
                    SkillAttempt.tenant_id == c.scope.tenant_id,
                    SkillAttempt.id == parent_attempt_id,
                )
            )
            if (
                parent_root is None
                or parent_root.snapshot != parent.model_dump(mode="json")
                or parent_attempt is None
                or parent_attempt.snapshot != native.model_dump(mode="json")
                or parent_attempt.registration_id != parent_id
                or parent_attempt.task_id != c.owner_id
                or parent_attempt.checksum != checksum
                or parent_attempt.admitted_by != c.actor_principal_id
                or (
                    root.parent_skill_run_id,
                    root.tool_slot,
                    root.native_request_hash,
                    attempt.parent_skill_attempt_id,
                )
                != (parent_id, self._binding.binding_id, native.request_checksum, parent_attempt_id)
            ):
                raise IdempotencyConflict("Recorded Tool dispatch lost its real Skill parent")
        elif (
            root.parent_skill_run_id,
            root.tool_slot,
            root.native_request_hash,
            attempt.parent_skill_attempt_id,
        ) != (None, None, None, None):
            raise IdempotencyConflict("Recorded direct Tool dispatch has a Skill parent")
