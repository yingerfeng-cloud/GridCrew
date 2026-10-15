"""Persist one native admission; a repeat is historical fact, never permission to resend.

The Gateway still needs actual parameter/dependency, target, action and receipt checks.
This module does not invoke a handler, create a send/result, or advance a Task.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import cast
from uuid import UUID, uuid5

from gridcrew_application import IdempotencyConflict, InvalidMutation, MutationMetadata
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
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.capability_attempt_models import SkillAttempt, ToolCallAttempt
from gridcrew_persistence.capability_models import SkillRun, ToolCall
from gridcrew_persistence.capability_registrations import SqlCapabilityRegistrations
from gridcrew_persistence.change_log import append_change
from gridcrew_persistence.model_execution import _binding
from gridcrew_persistence.models import ActivityOperation, Task


@dataclass(frozen=True, slots=True)
class CapabilityAttemptAdmission:
    registration_id: UUID
    attempt_id: UUID
    number: int
    existing: bool


class SqlCapabilityAttempts:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        registrations: SqlCapabilityRegistrations,
        native: NativeTaskAgentAttemptVerifier,
    ) -> None:
        self._sessions, self._registrations, self._native = sessions, registrations, native

    async def admit(self, request: TaskAgentStepRequest) -> CapabilityAttemptAdmission:
        request = TaskAgentStepRequest.model_validate(request.model_dump())
        c, ref = request.decision.inputs.context, request.step.capability
        operation_id, digest = capability_operation_id(request), capability_request_hash(request)
        identity = uuid5(operation_id, "registration")
        root_type = SkillRun if ref.kind == "skill" else ToolCall
        model = SkillAttempt if ref.kind == "skill" else ToolCallAttempt
        kind = "skill_run" if ref.kind == "skill" else "tool_call"
        async with self._sessions() as session, session.begin():
            # Serialize all Task tool admissions, including different registrations.
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": f"capability-attempt-task:{c.scope.tenant_id}:{c.owner_id}"},
            )
            context = await self._registrations._authorize(session, request)
            operation = await session.scalar(
                select(ActivityOperation)
                .where(
                    ActivityOperation.tenant_id == c.scope.tenant_id,
                    ActivityOperation.operation_id == operation_id,
                )
                .with_for_update()
            )
            root = cast(
                SkillRun | ToolCall | None,
                await session.scalar(
                    select(root_type).where(
                        root_type.tenant_id == c.scope.tenant_id,
                        root_type.id == identity,
                    )
                ),
            )
            candidate = request.decision.cognition.decision
            assert candidate is not None
            if (
                root is None
                or operation is None
                or (
                    root.operation_id,
                    root.request_hash,
                    root.snapshot,
                    root.task_id,
                    root.release_id,
                    root.organization_id,
                    root.workspace_id,
                    root.capability_id,
                    root.capability_version,
                    root.decision_evidence_id,
                    root.created_by,
                    operation.task_id,
                    operation.operation_type,
                    operation.target_type,
                    operation.target_id,
                    operation.request_hash,
                    operation.state,
                )
                != (
                    operation_id,
                    digest,
                    request.model_dump(mode="json"),
                    c.owner_id,
                    c.release.object_id,
                    c.scope.organization_id,
                    c.scope.workspace_id,
                    ref.object_id,
                    ref.version,
                    candidate.evidence_id,
                    context.principal_id,
                    c.owner_id,
                    kind,
                    ref.kind,
                    ref.object_id,
                    digest,
                    "claimed",
                )
            ):
                raise IdempotencyConflict(
                    "Attempt needs its original pending capability registration"
                )
            await self._registrations._source.read(request)
            task = await session.scalar(
                select(Task).where(Task.tenant_id == c.scope.tenant_id, Task.id == c.owner_id)
            )
            if task is None:
                raise InvalidMutation("Capability attempt requires its concrete Task")
            binding = await _binding(session, task, request.decision.inputs, "reuse")
            native = TaskAgentNativeAttempt.model_validate(
                (await self._native.native_attempt(binding, request)).model_dump()
            )
            if native.binding != binding or native.request_checksum != task_step_request_checksum(
                request
            ):
                raise InvalidMutation("Native capability identity differs from its exact step")
            rows = cast(
                tuple[SkillAttempt | ToolCallAttempt, ...],
                tuple(
                    (
                        await session.scalars(
                            select(model)
                            .where(
                                model.tenant_id == c.scope.tenant_id,
                                model.registration_id == identity,
                            )
                            .order_by(model.number)
                        )
                    ).all()
                ),
            )
            if len(rows) > 3 or operation.attempt_count != len(rows):
                raise IdempotencyConflict("Capability attempt counter differs from its facts")
            previous = None
            for number, row in enumerate(rows, 1):
                old = TaskAgentNativeAttempt.model_validate(row.snapshot)
                checksum = payload_checksum(old.model_dump(mode="json"))
                if (
                    row.tenant_id,
                    row.registration_id,
                    row.task_id,
                    row.number,
                    row.checksum,
                    row.id,
                    row.namespace,
                    row.workflow_id,
                    row.native_run_id,
                    row.run_generation,
                    row.native_activity_id,
                    row.native_attempt,
                    row.admitted_by,
                    old.request_checksum,
                ) != (
                    c.scope.tenant_id,
                    identity,
                    c.owner_id,
                    number,
                    checksum,
                    uuid5(identity, checksum),
                    old.binding.namespace,
                    old.binding.workflow_id,
                    old.binding.run_id,
                    old.binding.run_generation,
                    old.activity_id,
                    old.attempt,
                    context.principal_id,
                    native.request_checksum,
                ):
                    raise IdempotencyConflict("Original capability attempt identity differs")
                if old == native:
                    previous = row
            if previous is None and len(rows) >= 3:
                raise InvalidMutation("Capability has exhausted its three attempts")
            if previous is None and ref.kind == "tool":
                used = await session.scalar(
                    select(func.count())
                    .select_from(ToolCallAttempt)
                    .where(
                        ToolCallAttempt.tenant_id == c.scope.tenant_id,
                        ToolCallAttempt.task_id == c.owner_id,
                    )
                )
                if not isinstance(used, int) or isinstance(used, bool) or not 0 <= used < 4:
                    raise InvalidMutation("Task has no remaining tool admission budget")
            await self._registrations._source.read(request)
            if await self._native.native_attempt(binding, request) != native:
                raise InvalidMutation("Native capability attempt changed during admission")
            context = await self._registrations._authorize(session, request)
            if previous is not None:
                return CapabilityAttemptAdmission(identity, previous.id, previous.number, True)
            number = len(rows) + 1
            checksum = payload_checksum(native.model_dump(mode="json"))
            attempt_id = uuid5(identity, checksum)
            session.add(
                model(
                    id=attempt_id,
                    tenant_id=c.scope.tenant_id,
                    registration_id=identity,
                    task_id=c.owner_id,
                    number=number,
                    run_generation=binding.run_generation,
                    namespace=binding.namespace,
                    workflow_id=binding.workflow_id,
                    native_run_id=binding.run_id,
                    native_activity_id=native.activity_id,
                    native_attempt=native.attempt,
                    snapshot=native.model_dump(mode="json"),
                    checksum=checksum,
                    admitted_by=context.principal_id,
                    admitted_at=datetime.now(UTC),
                )
            )
            await session.flush()
            operation.attempt_count = number
            await append_change(
                session,
                context=context,
                metadata=MutationMetadata(
                    action=kind + ":attempt_admitted",
                    idempotency_key=f"capability-attempt:{attempt_id}",
                    request_digest=checksum,
                    policy_versions=context.policy_versions,
                ),
                object_type=kind,
                object_id=identity,
                object_version=number + 1,
                result={"id": str(identity), "attempt_id": str(attempt_id), "number": number},
                before=None,
                organization_id=c.scope.organization_id,
                workspace_id=c.scope.workspace_id,
            )
        return CapabilityAttemptAdmission(identity, attempt_id, number, False)
