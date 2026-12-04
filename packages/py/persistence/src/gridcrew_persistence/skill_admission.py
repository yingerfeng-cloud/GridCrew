"""Shared original Skill admission verification, without execution or result synthesis."""

from uuid import uuid5

from gridcrew_application import IdempotencyConflict, InvalidMutation
from gridcrew_application.capability_identity import (
    capability_operation_id,
    capability_request_hash,
)
from gridcrew_application.model_execution import NativeTaskAgentAttemptVerifier
from gridcrew_contracts.task_agent import (
    TaskAgentNativeAttempt,
    TaskAgentStepRequest,
    task_step_request_checksum,
)
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.capability_attempt_models import SkillAttempt
from gridcrew_persistence.capability_attempts import CapabilityAttemptAdmission
from gridcrew_persistence.capability_call_checks import (
    CheckedCapabilityCall,
    SqlCapabilityCallChecks,
)
from gridcrew_persistence.capability_models import SkillRun
from gridcrew_persistence.model_execution import _binding
from gridcrew_persistence.models import ActivityOperation, Task
from gridcrew_persistence.task_agent_steps import TaskAgentStepSourceRead


async def verify_skill_current(
    session: AsyncSession,
    request: TaskAgentStepRequest,
    admitted: CapabilityAttemptAdmission,
    checked: CheckedCapabilityCall,
    *,
    checks: SqlCapabilityCallChecks,
    native_verifier: NativeTaskAgentAttemptVerifier,
    label: str,
    _source: TaskAgentStepSourceRead | None = None,
) -> TaskAgentNativeAttempt:
    c = request.decision.inputs.context
    op_id, digest = capability_operation_id(request), capability_request_hash(request)
    root = await session.scalar(
        select(SkillRun).where(
            SkillRun.tenant_id == c.scope.tenant_id, SkillRun.id == admitted.registration_id
        )
    )
    operation = await session.scalar(
        select(ActivityOperation)
        .where(
            ActivityOperation.tenant_id == c.scope.tenant_id,
            ActivityOperation.operation_id == op_id,
        )
        .with_for_update()
    )
    attempt = await session.scalar(
        select(SkillAttempt).where(
            SkillAttempt.tenant_id == c.scope.tenant_id, SkillAttempt.id == admitted.attempt_id
        )
    )
    candidate = request.decision.cognition.decision
    ref = request.step.capability
    if (
        root is None
        or operation is None
        or attempt is None
        or candidate is None
        or (
            root.id,
            root.operation_id,
            root.request_hash,
            root.snapshot,
            root.task_id,
            root.release_id,
            root.organization_id,
            root.workspace_id,
            root.capability_id,
            root.capability_version,
            root.created_by,
            root.decision_evidence_id,
            attempt.registration_id,
            attempt.task_id,
            attempt.number,
            attempt.admitted_by,
            operation.task_id,
            operation.operation_type,
            operation.target_type,
            operation.target_id,
            operation.request_hash,
            operation.state,
            operation.attempt_count,
        )
        != (
            uuid5(op_id, "registration"),
            op_id,
            digest,
            request.model_dump(mode="json"),
            c.owner_id,
            c.release.object_id,
            c.scope.organization_id,
            c.scope.workspace_id,
            ref.object_id,
            ref.version,
            c.actor_principal_id,
            candidate.evidence_id,
            root.id,
            c.owner_id,
            admitted.number,
            c.actor_principal_id,
            c.owner_id,
            "skill_run",
            "skill",
            ref.object_id,
            digest,
            "claimed",
            admitted.number,
        )
    ):
        raise IdempotencyConflict(f"{label} lost its current original pending admission")
    await (_source or checks._registrations._source.read)(request)
    task = await session.scalar(
        select(Task).where(Task.tenant_id == c.scope.tenant_id, Task.id == c.owner_id)
    )
    if task is None:
        raise InvalidMutation(f"{label} requires its concrete Task")
    binding = await _binding(session, task, request.decision.inputs, "reuse")
    native = TaskAgentNativeAttempt.model_validate(
        (await native_verifier.native_attempt(binding, request)).model_dump()
    )
    checksum = payload_checksum(native.model_dump(mode="json"))
    if (
        native.binding != binding
        or native.request_checksum != task_step_request_checksum(request)
        or (
            attempt.id,
            attempt.snapshot,
            attempt.checksum,
            attempt.namespace,
            attempt.workflow_id,
            attempt.native_run_id,
            attempt.run_generation,
            attempt.native_activity_id,
            attempt.native_attempt,
        )
        != (
            uuid5(root.id, checksum),
            native.model_dump(mode="json"),
            checksum,
            binding.namespace,
            binding.workflow_id,
            binding.run_id,
            binding.run_generation,
            native.activity_id,
            native.attempt,
        )
    ):
        raise IdempotencyConflict(
            f"{label} native identity differs from its actual admitted attempt"
        )
    if await checks._current(session, request, checked.parameters) != checked:
        raise InvalidMutation(f"{label} permissions or input changed during native verification")
    return native
