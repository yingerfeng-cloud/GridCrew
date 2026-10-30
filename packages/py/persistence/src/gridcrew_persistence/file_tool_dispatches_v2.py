"""Fence V2 real file I/O with a committed dispatch and the original native attempt.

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
from gridcrew_application.artifacts import ArtifactReadCheck
from gridcrew_application.authorization_capture import capture_authorizations
from gridcrew_application.capability_identity import (
    capability_operation_id,
    capability_request_hash,
    nested_tool_operation_id,
    nested_tool_request_hash,
)
from gridcrew_application.model_execution import NativeTaskAgentAttemptVerifier
from gridcrew_application.task_file_tools import FileToolDispatchPending, FileToolRequest
from gridcrew_application.task_file_tools_v2 import FileToolDispatchV2
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.file_inspection_v2 import FILE_TOOL_BINDING_V2, FileInspectionOutputV2
from gridcrew_contracts.file_tool_dispatches_v2 import FileToolDispatchDocumentV2
from gridcrew_contracts.platform_skills import FileInspectionInput
from gridcrew_contracts.task_agent import (
    TaskAgentNestedToolRequest,
    TaskAgentStepRequest,
)
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import AssetKind, payload_checksum
from gridcrew_domain.registry import DeploymentBinding
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.capability_attempt_models import ToolCallAttempt
from gridcrew_persistence.capability_attempts import (
    CapabilityAttemptAdmission,
    SqlCapabilityAttempts,
)
from gridcrew_persistence.capability_call_checks import (
    CheckedCapabilityCall,
    SqlCapabilityCallChecks,
)
from gridcrew_persistence.capability_outputs import _Read
from gridcrew_persistence.change_log import append_change
from gridcrew_persistence.file_tool_authorizations_v2 import SqlFileToolReadAuthorizationsV2
from gridcrew_persistence.file_tool_dispatch_models import FileToolDispatchRecord
from gridcrew_persistence.pending_tool_checks import SqlPendingToolChecks
from gridcrew_persistence.task_agent_steps import TaskAgentStepSourceRead
from gridcrew_persistence.tool_authorizations import tool_authorization_capture_envelope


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


class SqlFileToolDispatchesV2(SqlPendingToolChecks):
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        checks: SqlCapabilityCallChecks,
        attempts: SqlCapabilityAttempts,
        native: NativeTaskAgentAttemptVerifier,
        binding: DeploymentBinding,
        *,
        authorizations: SqlFileToolReadAuthorizationsV2 | None = None,
    ) -> None:
        if (
            binding.kind != AssetKind.TOOL
            or binding.binding_id != FILE_TOOL_BINDING_V2
            or binding.input_schema_checksum
            != payload_checksum(FileInspectionInput.model_json_schema())
            or binding.output_schema_checksum
            != payload_checksum(FileInspectionOutputV2.model_json_schema())
        ):
            raise ValueError("File dispatch needs the deployed typed file Tool binding")
        self._sessions, self._checks, self._attempts = sessions, checks, attempts
        self._native, self._binding = native, binding
        self._authorizations = authorizations

    async def _check(
        self,
        request: FileToolRequest,
        *,
        _source: TaskAgentStepSourceRead | None = None,
        _states: list[_Read] | None = None,
    ) -> CheckedCapabilityCall:
        checked = (
            (await self._checks._check_nested(request, _source=_source, _states=_states))[0]
            if isinstance(request, TaskAgentNestedToolRequest)
            else await self._checks.check(request, _source=_source, _states=_states)
        )
        await self._check_binding(checked)
        return checked

    async def _check_binding(self, checked: CheckedCapabilityCall) -> None:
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

    async def _refresh(
        self, session: AsyncSession, request: FileToolRequest, checked: CheckedCapabilityCall
    ) -> CheckedCapabilityCall:
        parent, _, _ = _identity(request)
        last = await self._checks._current(session, parent, checked.parameters)
        return (
            replace(last, capability=request.tool)
            if isinstance(request, TaskAgentNestedToolRequest)
            else last
        )

    async def claim(self, request: FileToolRequest) -> FileToolDispatchV2:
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
            document = FileToolDispatchDocumentV2(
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
                read_authorization_protocol="gridcrew.file_tool.read.v1",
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
        return FileToolDispatchV2(document, checked.subject, request, token)

    async def recorded(
        self, session: AsyncSession, dispatch: FileToolDispatchV2
    ) -> FileToolDispatchDocumentV2:
        """Immutable owner/source proof for recording a completed, possibly late read.

        This does not authorize another read or application to the current Task.
        The independent collector must separately hold current publication permissions.
        """
        request = _request(dispatch.request)
        document = FileToolDispatchDocumentV2.model_validate(dispatch.document.model_dump())
        parent, _, digest = _identity(request)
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
        await self._recorded_sources(
            session, request, document.registration_id, document.attempt_id, document.native_attempt
        )
        return document

    async def _read_lock(self, session: AsyncSession, dispatch: FileToolDispatchV2) -> None:
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {
                "key": (
                    f"capability-attempt-task:{dispatch.subject.tenant_id}:"
                    f"{dispatch.document.task_id}"
                )
            },
        )

    async def validate(self, dispatch: FileToolDispatchV2) -> None:
        async with self._sessions() as session, session.begin():
            await self._read_lock(session, dispatch)
            await self._validate_current(session, dispatch)

    async def authorize_read(self, dispatch: FileToolDispatchV2, check: ArtifactReadCheck) -> None:
        writer = self._authorizations
        if (
            writer is None
            or dispatch.document.read_authorization_protocol != "gridcrew.file_tool.read.v1"
        ):
            raise InvalidMutation(
                "File read requires its current controlled authorization producer"
            )
        async with self._sessions() as session:
            await writer.require_unused(session, dispatch)
        with capture_authorizations() as first:
            async with self._sessions() as session:
                sources = await writer.sources(session, dispatch, self._checks)
            await self.validate(dispatch)
            original = await check()
        envelope = sources.envelope(
            tool_authorization_capture_envelope(first, max_bytes=1048576), original
        )
        prepared = await writer.prepare(dispatch, envelope)
        async with self._sessions() as session, session.begin():
            await self._read_lock(session, dispatch)
            await writer.require_unused(session, dispatch)
            with capture_authorizations() as final:
                latest = await writer.sources(session, dispatch, self._checks)
                await self._validate_current(session, dispatch)
                current = await check()
            if (
                current != original
                or latest.envelope(
                    tool_authorization_capture_envelope(final, max_bytes=1048576), current
                )
                != envelope
            ):
                raise InvalidMutation(
                    "File read authority or source changed during private storage"
                )
            collector, task = await writer.collector_context(session, dispatch)
            if (task.owner_principal_id, task.requester_principal_id) != (
                latest.task_owner_principal_id,
                latest.requester_principal_id,
            ):
                raise InvalidMutation("File authorization Task ownership changed before commit")
            await writer.commit(session, dispatch, prepared, collector, task)

    async def _validate_current(self, session: AsyncSession, dispatch: FileToolDispatchV2) -> None:
        request = _request(dispatch.request)
        parent, _, _ = _identity(request)
        reader = self._checks._registrations._source
        outputs = self._checks._outputs
        needs_outputs = bool(parent.dependencies or parent.step.depends_on)
        shared_outputs = outputs is not None and outputs._registrations._source is reader
        if parent.approval is not None or (needs_outputs and not shared_outputs):
            # Preserve approved and independently sourced dependencies' full path.
            await self._validate_dispatch(session, dispatch, request, await self._check(request))
            return

        def require_source_binding() -> None:
            if self._checks._registrations._source is not reader:
                raise InvalidMutation("File source reader changed during validation")
            if needs_outputs and (
                outputs is None
                or self._checks._outputs is not outputs
                or outputs._registrations._source is not reader
            ):
                raise InvalidMutation("File dependency source changed during validation")

        async def authorize(exact: TaskAgentStepRequest) -> None:
            require_source_binding()
            async with self._sessions() as current:
                await self._checks._registrations._authorize(current, exact)
            require_source_binding()

        async with reader.bracketed_read(parent, authorize) as source:
            states: list[_Read] = []
            require_source_binding()
            checked = await self._check(request, _source=source.read, _states=states)
            require_source_binding()
            document, admitted = await self._validate_dispatch(
                session, dispatch, request, checked, _source=source.read
            )

            async def refresh() -> None:
                if states:
                    if (
                        outputs is None
                        or self._checks._outputs is not outputs
                        or outputs._registrations._source is not reader
                    ):
                        raise InvalidMutation("File output source changed during validation")
                    await outputs.recheck_read_states(states)
                await self._check_binding(checked)
                latest_native = await self._current(
                    session, request, admitted, checked, _source=source.read
                )
                if latest_native != document.native_attempt:
                    raise IdempotencyConflict("File native attempt changed during source proof")
                if self._checks._registrations._source is not reader:
                    raise InvalidMutation("File source reader changed during final refresh")
                if self._checks._outputs is not outputs or (
                    states and (outputs is None or outputs._registrations._source is not reader)
                ):
                    raise InvalidMutation("File output reader changed during final refresh")

            await source.finish(refresh)

    async def _validate_dispatch(
        self,
        session: AsyncSession,
        dispatch: FileToolDispatchV2,
        request: FileToolRequest,
        checked: CheckedCapabilityCall,
        *,
        _source: TaskAgentStepSourceRead | None = None,
    ) -> tuple[FileToolDispatchDocumentV2, CapabilityAttemptAdmission]:
        parent, _, _ = _identity(request)
        c = parent.decision.inputs.context
        if dispatch.subject != checked.subject:
            raise IdempotencyConflict("File dispatch owner or original request differs")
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
        admitted = CapabilityAttemptAdmission(
            document.registration_id, document.attempt_id, attempt.number, True
        )
        native = await self._current(session, request, admitted, checked, _source=_source)
        if native != document.native_attempt:
            raise IdempotencyConflict("File dispatch native identity changed before I/O")
        return document, admitted
