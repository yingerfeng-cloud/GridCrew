"""Persist one native admission; a repeat is historical fact, never permission to resend.

The Gateway still needs actual parameter/dependency, target, action and receipt checks.
This module does not invoke a handler, create a send/result, or advance a Task.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import cast
from uuid import UUID, uuid5

from gridcrew_application import IdempotencyConflict, InvalidMutation, MutationMetadata
from gridcrew_application.capability_identity import (
    capability_operation_id,
    capability_request_hash,
    nested_tool_operation_id,
    nested_tool_request_hash,
)
from gridcrew_application.model_execution import NativeTaskAgentAttemptVerifier
from gridcrew_contracts.task_agent import (
    TaskAgentNativeAttempt,
    TaskAgentNestedToolRequest,
    TaskAgentStepRequest,
    task_step_request_checksum,
)
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.capability_attempt_models import SkillAttempt, ToolCallAttempt
from gridcrew_persistence.capability_models import SkillRun, ToolCall
from gridcrew_persistence.capability_registrations import SqlCapabilityRegistrations
from gridcrew_persistence.change_log import append_change
from gridcrew_persistence.model_execution import _binding
from gridcrew_persistence.models import ActivityOperation, Task
from gridcrew_persistence.nested_tool_calls import SqlNestedToolCalls
from gridcrew_persistence.task_agent_steps import _BracketedStepRead
from gridcrew_persistence.tool_operation_budget import used_tool_operations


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
        nested: SqlNestedToolCalls | None = None,
    ) -> None:
        self._sessions, self._registrations, self._native = sessions, registrations, native
        self._nested = nested

    async def admit(self, request: TaskAgentStepRequest) -> CapabilityAttemptAdmission:
        request = TaskAgentStepRequest.model_validate(request.model_dump())
        return await self._admit(request, None)

    async def admit_nested(self, request: TaskAgentNestedToolRequest) -> CapabilityAttemptAdmission:
        request = TaskAgentNestedToolRequest.model_validate(request.model_dump())
        if self._nested is None:
            raise InvalidMutation("Nested Tool source verification is unavailable")
        reader, nested = self._registrations._source, self._nested
        if request.parent.approval is not None or nested._registrations._source is not reader:
            return await self._admit(request.parent, request)

        def require_binding() -> None:
            if (
                self._registrations._source is not reader
                or self._nested is not nested
                or nested._registrations._source is not reader
            ):
                raise InvalidMutation("Nested admission source reader changed")

        async def authorize(exact: TaskAgentStepRequest) -> None:
            require_binding()
            async with self._sessions() as session:
                await self._registrations._authorize(session, exact)
            require_binding()

        async with reader.bracketed_read(request.parent, authorize) as source:
            # _admit finishes this read before adding or changing any attempt fact.
            return await self._admit(
                request.parent, request, _scope=source, _require_binding=require_binding
            )

    async def _admit(
        self,
        request: TaskAgentStepRequest,
        nested: TaskAgentNestedToolRequest | None,
        *,
        _scope: _BracketedStepRead | None = None,
        _require_binding: Callable[[], None] | None = None,
    ) -> CapabilityAttemptAdmission:
        source_read = self._registrations._source.read if _scope is None else _scope.read
        c = request.decision.inputs.context
        ref = request.step.capability if nested is None else nested.tool
        operation_id = (
            capability_operation_id(request) if nested is None else nested_tool_operation_id(nested)
        )
        digest = (
            capability_request_hash(request) if nested is None else nested_tool_request_hash(nested)
        )
        snapshot = (request if nested is None else nested).model_dump(mode="json")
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
            checked_nested = None
            if nested is not None:
                assert self._nested is not None
                checked_nested = await self._nested.current(
                    session, nested, _source=None if _scope is None else _scope.read
                )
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
                    snapshot,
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
            if isinstance(root, ToolCall):
                expected_parent = (
                    (None, None, None)
                    if checked_nested is None
                    else (
                        checked_nested.parent_run_id,
                        checked_nested.contract.binding.binding_id,
                        checked_nested.native.request_checksum,
                    )
                )
                if (
                    root.parent_skill_run_id,
                    root.tool_slot,
                    root.native_request_hash,
                ) != expected_parent:
                    raise IdempotencyConflict("Tool registration parent binding differs")
            await source_read(request)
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
                if isinstance(row, ToolCallAttempt):
                    if checked_nested is None:
                        if row.parent_skill_attempt_id is not None:
                            raise IdempotencyConflict("Direct Tool attempt has a Skill parent")
                    else:
                        parent_attempt = await session.scalar(
                            select(SkillAttempt).where(
                                SkillAttempt.tenant_id == c.scope.tenant_id,
                                SkillAttempt.id == row.parent_skill_attempt_id,
                            )
                        )
                        if parent_attempt is None or (
                            parent_attempt.registration_id,
                            parent_attempt.task_id,
                            parent_attempt.snapshot,
                            parent_attempt.checksum,
                            parent_attempt.admitted_by,
                            parent_attempt.id,
                        ) != (
                            checked_nested.parent_run_id,
                            c.owner_id,
                            row.snapshot,
                            checksum,
                            context.principal_id,
                            uuid5(checked_nested.parent_run_id, checksum),
                        ):
                            raise IdempotencyConflict(
                                "Nested Tool attempt lost its admitted parent"
                            )
                if old == native:
                    previous = row
            if previous is None and len(rows) >= 3:
                raise InvalidMutation("Capability has exhausted its three attempts")
            if previous is None and ref.kind == "tool":
                used = await used_tool_operations(session, c.scope.tenant_id, c.owner_id)
                if not 0 <= used < 4:
                    raise InvalidMutation("Task has no remaining tool admission budget")
            await source_read(request)
            if await self._native.native_attempt(binding, request) != native:
                raise InvalidMutation("Native capability attempt changed during admission")
            if nested is not None:
                assert self._nested is not None
                if (
                    await self._nested.current(
                        session, nested, _source=None if _scope is None else _scope.read
                    )
                    != checked_nested
                ):
                    raise InvalidMutation("Nested parent changed during Tool admission")
            context = await self._registrations._authorize(session, request)
            if _scope is not None:

                async def refresh() -> None:
                    nonlocal context
                    assert self._nested is not None and nested is not None
                    if await self._native.native_attempt(binding, request) != native:
                        raise InvalidMutation("Native capability attempt changed during admission")
                    if (
                        await self._nested.current(session, nested, _source=_scope.read)
                        != checked_nested
                    ):
                        raise InvalidMutation("Nested parent changed during complete source proof")
                    context = await self._registrations._authorize(session, request)
                    assert _require_binding is not None
                    _require_binding()

                await _scope.finish(refresh)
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
                    **(
                        {
                            "parent_skill_attempt_id": (
                                None if checked_nested is None else checked_nested.parent_attempt_id
                            )
                        }
                        if ref.kind == "tool"
                        else {}
                    ),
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
