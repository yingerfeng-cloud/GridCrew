"""Fence real file I/O with a committed dispatch and the original native attempt.

Admission can be reused; a dispatch cannot. This service never marks a Task complete,
publishes Evidence, or treats an interrupted/unknown read as a successful result.
"""

import hashlib
import hmac
from dataclasses import replace
from datetime import UTC, datetime
from typing import cast
from uuid import UUID, uuid4, uuid5

from gridcrew_application import (
    AuthenticationMethod,
    IdempotencyConflict,
    InvalidMutation,
    MutationMetadata,
)
from gridcrew_application.capability_identity import (
    capability_operation_id,
    capability_request_hash,
    nested_tool_operation_id,
    nested_tool_request_hash,
)
from gridcrew_application.model_execution import NativeTaskAgentAttemptVerifier
from gridcrew_application.task_file_tools import (
    FileToolDispatch,
    FileToolDispatchPending,
    FileToolRequest,
)
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.file_tool_dispatches import FILE_TOOL_BINDING, FileToolDispatchDocument
from gridcrew_contracts.platform_skills import FileInspectionInput, FileInspectionOutput
from gridcrew_contracts.task_agent import (
    TaskAgentNativeAttempt,
    TaskAgentNestedToolRequest,
    TaskAgentStepRequest,
    task_step_request_checksum,
)
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import AssetKind, payload_checksum
from gridcrew_domain.registry import DeploymentBinding
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.capability_attempt_models import SkillAttempt, ToolCallAttempt
from gridcrew_persistence.capability_attempts import (
    CapabilityAttemptAdmission,
    SqlCapabilityAttempts,
)
from gridcrew_persistence.capability_call_checks import (
    CheckedCapabilityCall,
    SqlCapabilityCallChecks,
)
from gridcrew_persistence.capability_models import SkillRun, ToolCall
from gridcrew_persistence.change_log import append_change
from gridcrew_persistence.file_tool_dispatch_models import FileToolDispatchRecord
from gridcrew_persistence.model_execution import _binding
from gridcrew_persistence.models import ActivityOperation, Task


def _request(request: FileToolRequest) -> FileToolRequest:
    cls = (
        TaskAgentNestedToolRequest
        if isinstance(request, TaskAgentNestedToolRequest)
        else TaskAgentStepRequest
    )
    value = cls.model_validate(request.model_dump())
    ref = value.tool if isinstance(value, TaskAgentNestedToolRequest) else value.step.capability
    if ref.kind != "tool":
        raise InvalidMutation("File dispatch requires a direct Tool or an admitted Skill's Tool")
    return value


def _identity(request: FileToolRequest) -> tuple[TaskAgentStepRequest, UUID, str]:
    if isinstance(request, TaskAgentNestedToolRequest):
        return request.parent, nested_tool_operation_id(request), nested_tool_request_hash(request)
    return request, capability_operation_id(request), capability_request_hash(request)


class SqlFileToolDispatches:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        checks: SqlCapabilityCallChecks,
        attempts: SqlCapabilityAttempts,
        native: NativeTaskAgentAttemptVerifier,
        binding: DeploymentBinding,
    ) -> None:
        if (
            binding.kind != AssetKind.TOOL
            or binding.binding_id != FILE_TOOL_BINDING
            or binding.input_schema_checksum
            != payload_checksum(FileInspectionInput.model_json_schema())
            or binding.output_schema_checksum
            != payload_checksum(FileInspectionOutput.model_json_schema())
        ):
            raise ValueError("File dispatch needs the deployed typed file Tool binding")
        self._sessions, self._checks, self._attempts = sessions, checks, attempts
        self._native, self._binding = native, binding

    async def _check(self, request: FileToolRequest) -> CheckedCapabilityCall:
        checked = (
            await self._checks.check_nested(request)
            if isinstance(request, TaskAgentNestedToolRequest)
            else await self._checks.check(request)
        )
        if type(checked.parameters) is not FileInspectionInput or checked.environment is not None:
            raise InvalidMutation("Only the exact local read-only file Tool can be dispatched")
        version = await self._checks._registry.get_version(
            checked.subject,
            AssetKind.TOOL,
            checked.capability.object_id,
            checked.capability.version,
        )
        descriptor = version.descriptor()
        if (
            descriptor.binding_id,
            descriptor.implementation_digest,
            descriptor.input_schema_checksum,
            descriptor.output_schema_checksum,
        ) != (
            self._binding.binding_id,
            self._binding.implementation_digest,
            self._binding.input_schema_checksum,
            self._binding.output_schema_checksum,
        ):
            raise InvalidMutation("File Tool differs from the deployed implementation")
        return checked

    async def _current(
        self,
        session: AsyncSession,
        request: FileToolRequest,
        admitted: CapabilityAttemptAdmission,
        checked: CheckedCapabilityCall,
    ) -> TaskAgentNativeAttempt:
        parent, operation_id, digest = _identity(request)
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
                checked.context.principal_id,
                admitted.registration_id,
                c.owner_id,
                admitted.number,
                checked.context.principal_id,
                "claimed",
                admitted.number,
            )
        ):
            raise IdempotencyConflict("File dispatch lost its current original pending admission")
        await self._checks._registrations._source.read(parent)
        task = await session.scalar(
            select(Task).where(Task.tenant_id == c.scope.tenant_id, Task.id == c.owner_id)
        )
        if task is None:
            raise InvalidMutation("File dispatch requires its concrete Task")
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
            raise IdempotencyConflict("File dispatch native attempt differs from its admission")
        if isinstance(request, TaskAgentNestedToolRequest):
            nested = await self._checks._nested.current(session, request)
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
                raise IdempotencyConflict("File dispatch lost its exact admitted Skill parent")
        elif (
            root.parent_skill_run_id,
            root.tool_slot,
            root.native_request_hash,
            row.parent_skill_attempt_id,
        ) != (None, None, None, None):
            raise IdempotencyConflict("Direct file dispatch cannot impersonate a nested Tool")
        # Source/native probes can suspend. Refresh actual resources and the final IAM snapshot.
        last = await self._checks._current(session, parent, checked.parameters)
        if isinstance(request, TaskAgentNestedToolRequest):
            last = replace(last, capability=request.tool)
        if last != checked:
            raise InvalidMutation("File dispatch parameters or current permissions changed")
        return native

    async def claim(self, request: FileToolRequest) -> FileToolDispatch:
        request = _request(request)
        checked = await self._check(request)
        if isinstance(request, TaskAgentNestedToolRequest):
            await self._checks._nested.register(request)
            admitted = await self._attempts.admit_nested(request)
        else:
            await self._checks._registrations.register(request)
            admitted = await self._attempts.admit(request)
        parent, _, digest = _identity(request)
        c = parent.decision.inputs.context
        dispatch_id = uuid5(admitted.attempt_id, "dispatch")
        token = uuid4()
        async with self._sessions() as session, session.begin():
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": f"capability-attempt-task:{c.scope.tenant_id}:{c.owner_id}"},
            )
            native = await self._current(session, request, admitted, checked)
            previous = await session.scalar(
                select(FileToolDispatchRecord).where(
                    FileToolDispatchRecord.tenant_id == c.scope.tenant_id,
                    FileToolDispatchRecord.attempt_id == admitted.attempt_id,
                )
            )
            if previous is not None:
                raise FileToolDispatchPending(
                    "This native file Tool attempt was already dispatched; "
                    "recover its outcome without resending"
                )
            document = FileToolDispatchDocument(
                registration_id=admitted.registration_id,
                attempt_id=admitted.attempt_id,
                task_id=c.owner_id,
                capability=checked.capability,
                request_checksum=digest,
                release_checksum=checked.release_checksum,
                parameter_checksum=checked.parameter_checksum,
                implementation_digest=self._binding.implementation_digest,
                output_schema_checksum=self._binding.output_schema_checksum,
                parameters=cast(FileInspectionInput, checked.parameters),
                native_attempt=native,
                actor_principal_id=checked.context.principal_id,
                timeout_seconds=checked.timeout_seconds,
                dispatched_at=datetime.now(UTC),
            )
            body = document.model_dump(mode="json")
            if len(assembly_bytes(body)) > 16384:
                raise InvalidMutation("File dispatch exceeds its bounded fact")
            checksum = payload_checksum(body)
            session.add(
                FileToolDispatchRecord(
                    id=dispatch_id,
                    tenant_id=c.scope.tenant_id,
                    registration_id=admitted.registration_id,
                    attempt_id=admitted.attempt_id,
                    task_id=c.owner_id,
                    body=body,
                    checksum=checksum,
                    owner_token_digest=hashlib.sha256(token.bytes).hexdigest(),
                    created_by=checked.context.principal_id,
                    created_at=document.dispatched_at,
                )
            )
            await session.flush()
            await append_change(
                session,
                context=checked.context,
                metadata=MutationMetadata(
                    action="tool_call:file_dispatched",
                    idempotency_key=f"file-dispatch:{dispatch_id}",
                    request_digest=checksum,
                    policy_versions=checked.context.policy_versions,
                ),
                object_type="tool_call",
                object_id=admitted.registration_id,
                object_version=admitted.number + 1,
                result={
                    "id": str(admitted.registration_id),
                    "attempt_id": str(admitted.attempt_id),
                    "dispatch_id": str(dispatch_id),
                },
                before=None,
                organization_id=c.scope.organization_id,
                workspace_id=c.scope.workspace_id,
            )
        return FileToolDispatch(document, checked.subject, request, token)

    async def recorded(
        self, session: AsyncSession, dispatch: FileToolDispatch
    ) -> FileToolDispatchDocument:
        """Immutable owner/source proof for recording a completed, possibly late read.

        This does not authorize another read or application to the current Task.
        The independent collector must separately hold current publication permissions.
        """
        request = _request(dispatch.request)
        document = FileToolDispatchDocument.model_validate(dispatch.document.model_dump())
        parent, operation_id, digest = _identity(request)
        c = parent.decision.inputs.context
        ref = (
            request.tool
            if isinstance(request, TaskAgentNestedToolRequest)
            else parent.step.capability
        )
        if (
            dispatch.subject.actor_type not in {ActorType.SERVICE, ActorType.DIGITAL_EMPLOYEE}
            or dispatch.subject.authentication_method != AuthenticationMethod.TRUSTED_SYSTEM
        ):
            raise IdempotencyConflict("Recorded file dispatch requires its original trusted actor")
        if (
            dispatch.subject.tenant_id,
            dispatch.subject.principal_id,
            document.task_id,
            document.actor_principal_id,
            document.capability,
            document.request_checksum,
            document.release_checksum,
            document.parameter_checksum,
            document.implementation_digest,
            document.output_schema_checksum,
        ) != (
            c.scope.tenant_id,
            c.actor_principal_id,
            c.owner_id,
            c.actor_principal_id,
            ref,
            digest,
            c.release.checksum,
            payload_checksum(document.parameters.model_dump(mode="json")),
            self._binding.implementation_digest,
            self._binding.output_schema_checksum,
        ):
            raise IdempotencyConflict("File dispatch owner or original request differs")
        row = await session.scalar(
            select(FileToolDispatchRecord).where(
                FileToolDispatchRecord.tenant_id == c.scope.tenant_id,
                FileToolDispatchRecord.id == uuid5(document.attempt_id, "dispatch"),
            )
        )
        if (
            row is None
            or row.body != document.model_dump(mode="json")
            or row.checksum != payload_checksum(row.body)
            or (row.registration_id, row.attempt_id, row.task_id, row.created_by, row.created_at)
            != (
                document.registration_id,
                document.attempt_id,
                document.task_id,
                document.actor_principal_id,
                document.dispatched_at,
            )
            or not hmac.compare_digest(
                row.owner_token_digest, hashlib.sha256(dispatch.owner_token.bytes).hexdigest()
            )
        ):
            raise IdempotencyConflict("File dispatch is not its actual persisted owner witness")
        root = await session.scalar(
            select(ToolCall).where(
                ToolCall.tenant_id == c.scope.tenant_id, ToolCall.id == document.registration_id
            )
        )
        attempt = await session.scalar(
            select(ToolCallAttempt).where(
                ToolCallAttempt.tenant_id == c.scope.tenant_id,
                ToolCallAttempt.id == document.attempt_id,
            )
        )
        native = document.native_attempt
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
                uuid5(document.registration_id, checksum),
                document.registration_id,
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
            raise IdempotencyConflict("Recorded file dispatch lost its immutable original attempt")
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
            raise IdempotencyConflict("Recorded file dispatch operation differs")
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
                raise IdempotencyConflict("Recorded file dispatch lost its real Skill parent")
        elif (
            root.parent_skill_run_id,
            root.tool_slot,
            root.native_request_hash,
            attempt.parent_skill_attempt_id,
        ) != (None, None, None, None):
            raise IdempotencyConflict("Recorded direct file dispatch has a Skill parent")
        return document

    async def validate(self, dispatch: FileToolDispatch) -> None:
        request = _request(dispatch.request)
        checked = await self._check(request)
        parent, _, _ = _identity(request)
        c = parent.decision.inputs.context
        if dispatch.subject != checked.subject:
            raise IdempotencyConflict("File dispatch owner or original request differs")
        async with self._sessions() as session, session.begin():
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": f"capability-attempt-task:{c.scope.tenant_id}:{c.owner_id}"},
            )
            document = await self.recorded(session, dispatch)
            if (
                document.capability,
                document.release_checksum,
                document.parameter_checksum,
                document.parameters,
                document.implementation_digest,
                document.output_schema_checksum,
                document.timeout_seconds,
            ) != (
                checked.capability,
                checked.release_checksum,
                checked.parameter_checksum,
                checked.parameters,
                self._binding.implementation_digest,
                self._binding.output_schema_checksum,
                checked.timeout_seconds,
            ):
                raise IdempotencyConflict("File dispatch is not its actual persisted owner witness")
            attempt = await session.scalar(
                select(ToolCallAttempt).where(
                    ToolCallAttempt.tenant_id == c.scope.tenant_id,
                    ToolCallAttempt.id == document.attempt_id,
                )
            )
            if attempt is None:
                raise InvalidMutation("File dispatch has no concrete attempt")
            native = await self._current(
                session,
                request,
                CapabilityAttemptAdmission(
                    document.registration_id, document.attempt_id, attempt.number, True
                ),
                checked,
            )
            if native != document.native_attempt:
                raise IdempotencyConflict("File dispatch native identity changed before I/O")
