"""Formal read-only document dispatch, fenced by the original Task/native admission."""

import hashlib
import hmac
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid4, uuid5

from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    IdempotencyConflict,
    InvalidMutation,
    MutationMetadata,
)
from gridcrew_application.authorization_capture import capture_authorizations
from gridcrew_application.connector_targets import (
    DOCUMENT_CONNECTOR_BINDING,
    ConnectorTargetCatalog,
)
from gridcrew_application.model_execution import NativeTaskAgentAttemptVerifier
from gridcrew_application.registry_resolution import scope_allows
from gridcrew_application.task_document_tools import (
    DocumentToolDispatch,
    DocumentToolDispatchPending,
)
from gridcrew_application.task_file_tools import FileToolRequest
from gridcrew_contracts.assembly import DependencyContract
from gridcrew_contracts.connector_environments import ProtectedConnectorTarget
from gridcrew_contracts.document_connector import DocumentReadInput, DocumentReadOutput
from gridcrew_contracts.document_tool_dispatches import (
    DOCUMENT_TOOL_BINDING,
    DocumentToolDispatchDocument,
)
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.task_agent import TaskAgentNestedToolRequest, TaskAgentStepRequest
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
from gridcrew_persistence.document_tool_dispatch_models import DocumentToolDispatchRecord
from gridcrew_persistence.pending_tool_checks import SqlPendingToolChecks, tool_request_identity
from gridcrew_persistence.task_agent_steps import TaskAgentStepSourceRead
from gridcrew_persistence.tool_authorizations import (
    SqlDocumentToolSendAuthorizations,
    document_tool_authorization_capture,
)


@dataclass(frozen=True, slots=True)
class _CheckedDocument:
    call: CheckedCapabilityCall
    connector: DependencyContract
    target: ProtectedConnectorTarget
    parent: CheckedCapabilityCall


def _request(request: FileToolRequest) -> FileToolRequest:
    cls = (
        TaskAgentNestedToolRequest
        if isinstance(request, TaskAgentNestedToolRequest)
        else TaskAgentStepRequest
    )
    value = cls.model_validate(request.model_dump())
    ref = value.tool if isinstance(value, TaskAgentNestedToolRequest) else value.step.capability
    if ref.kind != "tool":
        raise InvalidMutation("Formal document dispatch requires an actual Tool")
    return value


class SqlDocumentToolDispatches(SqlPendingToolChecks):
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        checks: SqlCapabilityCallChecks,
        attempts: SqlCapabilityAttempts,
        native: NativeTaskAgentAttemptVerifier,
        binding: DeploymentBinding,
        connector_binding: DeploymentBinding,
        targets: ConnectorTargetCatalog,
        *,
        authorizations: SqlDocumentToolSendAuthorizations | None = None,
    ) -> None:
        shape = (
            payload_checksum(DocumentReadInput.model_json_schema()),
            payload_checksum(DocumentReadOutput.model_json_schema()),
        )
        if (
            binding.kind,
            binding.binding_id,
            binding.input_schema_checksum,
            binding.output_schema_checksum,
        ) != (AssetKind.TOOL, DOCUMENT_TOOL_BINDING, *shape):
            raise ValueError("Document dispatch requires the deployed typed Tool binding")
        if (
            connector_binding.kind,
            connector_binding.binding_id,
            connector_binding.input_schema_checksum,
            connector_binding.output_schema_checksum,
        ) != (AssetKind.CONNECTOR, DOCUMENT_CONNECTOR_BINDING, *shape):
            raise ValueError("Document dispatch requires the deployed synthetic Connector binding")
        self._sessions, self._checks, self._attempts, self._native = (
            sessions,
            checks,
            attempts,
            native,
        )
        self._binding, self._connector_binding, self._targets = binding, connector_binding, targets
        self._authorizations = authorizations

    async def _check(
        self,
        request: FileToolRequest,
        *,
        _source: TaskAgentStepSourceRead | None = None,
        _states: list[_Read] | None = None,
    ) -> _CheckedDocument:
        if isinstance(request, TaskAgentNestedToolRequest):
            call, parent = await self._checks._check_nested(
                request, _source=_source, _states=_states
            )
        else:
            call = parent = await self._checks.check(request, _source=_source, _states=_states)
        return await self._check_enrollment(call, parent)

    async def _check_enrollment(
        self, call: CheckedCapabilityCall, parent: CheckedCapabilityCall
    ) -> _CheckedDocument:
        if type(call.parameters) is not DocumentReadInput or call.environment is None:
            raise InvalidMutation(
                "Formal document dispatch requires its exact input and pinned environment"
            )
        tool = await self._checks._registry.get_version(
            call.subject, AssetKind.TOOL, call.capability.object_id, call.capability.version
        )
        if tool.definition.binding != self._binding or len(tool.definition.dependencies) != 1:
            raise InvalidMutation(
                "Document Tool differs from its actual single-Connector implementation"
            )
        dep = tool.definition.dependencies[0]
        if dep.reference.kind != AssetKind.CONNECTOR:
            raise InvalidMutation("Document Tool dependency is not its real Connector")
        connector = await self._checks._registry.get_version(
            call.subject, AssetKind.CONNECTOR, dep.reference.object_id, dep.reference.version
        )
        if connector.descriptor() != dep or connector.definition.binding != self._connector_binding:
            raise InvalidMutation(
                "Document Connector differs from its pinned deployed implementation"
            )
        environment = await self._checks._environments.get_version(
            call.subject, call.environment, writing=True
        )
        target = self._targets.get(
            environment.object.scope, environment.snapshot.definition.target.target_key
        )
        if target is None:
            raise InvalidMutation("Document target is not currently enrolled")
        protected = ProtectedConnectorTarget.model_validate(target.payload())
        descriptor = DependencyContract.model_validate(dep.to_payload())
        if (
            environment.reference != call.environment
            or environment.object.status != "active"
            or environment.snapshot.definition.connector != descriptor
            or protected != environment.snapshot.definition.target
            or target.checksum != environment.snapshot.definition.target_checksum
            or not scope_allows(environment.object.scope, target.scope)
            or not scope_allows(environment.object.scope, dep.reference.scope)
            or call.timeout_seconds > target.request_timeout_seconds
        ):
            raise InvalidMutation("Formal document environment, target or bounded deadline differs")
        return _CheckedDocument(call, descriptor, protected, parent)

    async def _refresh(
        self, session: AsyncSession, request: FileToolRequest, checked: CheckedCapabilityCall
    ) -> CheckedCapabilityCall:
        # Citation inputs project to DocumentReadInput through check_nested, never a
        # caller supplied second parameter set. Refresh enrollment as well as IAM.
        return (await self._check(request)).call

    async def claim(self, request: FileToolRequest) -> DocumentToolDispatch:
        request = _request(request)
        parent, operation_id, digest = tool_request_identity(request)
        ref = (
            request.tool
            if isinstance(request, TaskAgentNestedToolRequest)
            else request.step.capability
        )
        if ref.kind != "tool":
            raise InvalidMutation("Formal document dispatch requires an actual Tool")
        checked = await self._check(request)
        if isinstance(request, TaskAgentNestedToolRequest):
            await self._checks._nested.register(request)
            admitted = await self._attempts.admit_nested(request)
        else:
            await self._checks._registrations.register(request)
            admitted = await self._attempts.admit(request)
        c = parent.decision.inputs.context
        identity = uuid5(admitted.attempt_id, "dispatch")
        token = uuid4()
        async with self._sessions() as session, session.begin():
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": f"capability-attempt-task:{c.scope.tenant_id}:{c.owner_id}"},
            )
            native = await self._current(session, request, admitted, checked.call)
            previous = await session.scalar(
                select(DocumentToolDispatchRecord).where(
                    DocumentToolDispatchRecord.tenant_id == c.scope.tenant_id,
                    DocumentToolDispatchRecord.attempt_id == admitted.attempt_id,
                )
            )
            if previous is not None:
                raise DocumentToolDispatchPending(
                    "This native document attempt already dispatched; "
                    "recover its outcome without resending"
                )
            assert isinstance(checked.call.parameters, DocumentReadInput)
            assert checked.call.environment is not None
            doc = DocumentToolDispatchDocument(
                registration_id=admitted.registration_id,
                operation_id=operation_id,
                attempt_id=admitted.attempt_id,
                task_id=c.owner_id,
                capability=ref,
                request_checksum=digest,
                release_checksum=checked.call.release_checksum,
                parameter_checksum=checked.call.parameter_checksum,
                implementation_digest=self._binding.implementation_digest,
                output_schema_checksum=self._binding.output_schema_checksum,
                parameters=checked.call.parameters,
                connector=checked.connector,
                environment=checked.call.environment,
                target=checked.target,
                target_checksum=payload_checksum(checked.target.model_dump(mode="json")),
                operation_key=f"task-document:{operation_id}",
                native_attempt=native,
                actor_principal_id=checked.call.context.principal_id,
                timeout_seconds=checked.call.timeout_seconds,
                dispatched_at=datetime.now(UTC),
                send_authorization_protocol="gridcrew.document_tool.send.v1",
            )
            body = doc.model_dump(mode="json")
            if len(assembly_bytes(body)) > 16384:
                raise InvalidMutation("Document dispatch exceeds its bounded fact")
            checksum = payload_checksum(body)
            session.add(
                DocumentToolDispatchRecord(
                    id=identity,
                    tenant_id=c.scope.tenant_id,
                    registration_id=admitted.registration_id,
                    attempt_id=admitted.attempt_id,
                    task_id=c.owner_id,
                    body=body,
                    checksum=checksum,
                    owner_token_digest=hashlib.sha256(token.bytes).hexdigest(),
                    created_by=checked.call.context.principal_id,
                    created_at=doc.dispatched_at,
                )
            )
            await session.flush()
            await append_change(
                session,
                context=checked.call.context,
                metadata=MutationMetadata(
                    action="tool_call:document_dispatched",
                    idempotency_key=f"document-dispatch:{identity}",
                    request_digest=checksum,
                    policy_versions=checked.call.context.policy_versions,
                ),
                object_type="tool_call",
                object_id=admitted.registration_id,
                object_version=admitted.number + 1,
                result={
                    "id": str(admitted.registration_id),
                    "attempt_id": str(admitted.attempt_id),
                    "dispatch_id": str(identity),
                },
                before=None,
                organization_id=c.scope.organization_id,
                workspace_id=c.scope.workspace_id,
            )
        return DocumentToolDispatch(doc, checked.call.subject, request, token)

    async def recorded(
        self, session: AsyncSession, dispatch: DocumentToolDispatch
    ) -> DocumentToolDispatchDocument:
        """Historical owner/source proof for capture; never permits another HTTP read."""
        request = _request(dispatch.request)
        doc = DocumentToolDispatchDocument.model_validate(dispatch.document.model_dump())
        parent, op_id, digest = tool_request_identity(request)
        c = parent.decision.inputs.context
        ref = (
            request.tool
            if isinstance(request, TaskAgentNestedToolRequest)
            else request.step.capability
        )
        if (
            dispatch.subject.actor_type not in {ActorType.SERVICE, ActorType.DIGITAL_EMPLOYEE}
            or dispatch.subject.authentication_method != AuthenticationMethod.TRUSTED_SYSTEM
        ):
            raise IdempotencyConflict("Document capture requires its original trusted actor")
        if (
            doc.task_id,
            doc.registration_id,
            doc.operation_id,
            doc.request_checksum,
            doc.release_checksum,
            doc.actor_principal_id,
            dispatch.subject.tenant_id,
            dispatch.subject.principal_id,
            doc.capability,
            doc.parameter_checksum,
            doc.implementation_digest,
            doc.output_schema_checksum,
            doc.connector.binding_id,
            doc.connector.implementation_digest,
            doc.connector.input_schema_checksum,
            doc.connector.output_schema_checksum,
        ) != (
            c.owner_id,
            uuid5(op_id, "registration"),
            op_id,
            digest,
            c.release.checksum,
            c.actor_principal_id,
            c.scope.tenant_id,
            c.actor_principal_id,
            ref,
            payload_checksum(doc.parameters.model_dump(mode="json")),
            self._binding.implementation_digest,
            self._binding.output_schema_checksum,
            self._connector_binding.binding_id,
            self._connector_binding.implementation_digest,
            self._connector_binding.input_schema_checksum,
            self._connector_binding.output_schema_checksum,
        ):
            raise IdempotencyConflict("Document capture differs from its immutable source")
        row = await session.scalar(
            select(DocumentToolDispatchRecord).where(
                DocumentToolDispatchRecord.tenant_id == c.scope.tenant_id,
                DocumentToolDispatchRecord.id == uuid5(doc.attempt_id, "dispatch"),
            )
        )
        if (
            row is None
            or row.body != doc.model_dump(mode="json")
            or row.checksum != payload_checksum(row.body)
            or (row.registration_id, row.attempt_id, row.task_id, row.created_by, row.created_at)
            != (
                doc.registration_id,
                doc.attempt_id,
                doc.task_id,
                doc.actor_principal_id,
                doc.dispatched_at,
            )
            or not hmac.compare_digest(
                row.owner_token_digest, hashlib.sha256(dispatch.owner_token.bytes).hexdigest()
            )
        ):
            raise IdempotencyConflict("Document capture is not its actual persisted owner witness")
        await self._recorded_sources(
            session, request, doc.registration_id, doc.attempt_id, doc.native_attempt
        )
        return doc

    async def _send_lock(self, session: AsyncSession, dispatch: DocumentToolDispatch) -> None:
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {
                "key": (
                    f"capability-attempt-task:{dispatch.subject.tenant_id}:"
                    f"{dispatch.document.task_id}"
                )
            },
        )

    async def validate(self, dispatch: DocumentToolDispatch) -> ActorContext:
        async with self._sessions() as session, session.begin():
            await self._send_lock(session, dispatch)
            return await self._validate_current(session, dispatch)

    async def authorize_send(self, dispatch: DocumentToolDispatch) -> ActorContext:
        writer = self._authorizations
        if (
            writer is None
            or dispatch.document.send_authorization_protocol != "gridcrew.document_tool.send.v1"
        ):
            raise InvalidMutation(
                "Document send requires its current controlled authorization producer"
            )
        async with self._sessions() as session:
            await writer.require_unused(session, dispatch)
        with capture_authorizations() as first:
            async with self._sessions() as session:
                sources = await writer.sources(session, dispatch, self._checks)
            context = await self.validate(dispatch)
        envelope = sources.envelope(document_tool_authorization_capture(first))
        prepared = await writer.prepare(dispatch, envelope)
        async with self._sessions() as session, session.begin():
            await self._send_lock(session, dispatch)
            await writer.require_unused(session, dispatch)
            with capture_authorizations() as final:
                latest = await writer.sources(session, dispatch, self._checks)
                current = await self._validate_current(session, dispatch)
            if (
                current != context
                or latest.envelope(document_tool_authorization_capture(final)) != envelope
            ):
                raise InvalidMutation(
                    "Document send authority or source changed during private storage"
                )
            collector, task = await writer.collector_context(session, dispatch)
            if (task.owner_principal_id, task.requester_principal_id) != (
                latest.task_owner_principal_id,
                latest.requester_principal_id,
            ):
                raise InvalidMutation("Tool authorization Task ownership changed before commit")
            await writer.commit(session, dispatch, prepared, collector, task)
        return current

    async def _validate_current(
        self, session: AsyncSession, dispatch: DocumentToolDispatch
    ) -> ActorContext:
        request = _request(dispatch.request)
        doc = DocumentToolDispatchDocument.model_validate(dispatch.document.model_dump())
        parent, operation_id, digest = tool_request_identity(request)
        c = parent.decision.inputs.context
        if doc.task_id != c.owner_id or doc.registration_id != uuid5(operation_id, "registration"):
            raise IdempotencyConflict("Document dispatch Task or registration identity differs")
        row = await session.scalar(
            select(DocumentToolDispatchRecord).where(
                DocumentToolDispatchRecord.tenant_id == c.scope.tenant_id,
                DocumentToolDispatchRecord.id == uuid5(doc.attempt_id, "dispatch"),
            )
        )
        if (
            row is None
            or row.body != doc.model_dump(mode="json")
            or row.checksum != payload_checksum(row.body)
            or (
                row.registration_id,
                row.attempt_id,
                row.task_id,
                row.created_by,
                row.created_at,
            )
            != (
                doc.registration_id,
                doc.attempt_id,
                c.owner_id,
                doc.actor_principal_id,
                doc.dispatched_at,
            )
            or not hmac.compare_digest(
                row.owner_token_digest, hashlib.sha256(dispatch.owner_token.bytes).hexdigest()
            )
        ):
            raise IdempotencyConflict("Document dispatch is not its actual persisted owner witness")
        attempt = await session.scalar(
            select(ToolCallAttempt).where(
                ToolCallAttempt.tenant_id == c.scope.tenant_id,
                ToolCallAttempt.id == doc.attempt_id,
            )
        )
        if attempt is None:
            raise InvalidMutation("Document dispatch lost its admitted attempt")
        # Deny before source object reads, then inspect only the actual persisted
        # owner/admission. These facts and the document actor grant no permission.
        await self._checks._registrations._authorize(session, parent)

        reader = self._checks._registrations._source
        outputs = self._checks._outputs
        needs_outputs = bool(parent.dependencies or parent.step.depends_on)
        shared_outputs = outputs is not None and outputs._registrations._source is reader

        def require_source_binding() -> None:
            if self._checks._registrations._source is not reader:
                raise InvalidMutation("Document source reader changed during validation")
            if needs_outputs and (
                outputs is None
                or self._checks._outputs is not outputs
                or outputs._registrations._source is not reader
            ):
                raise InvalidMutation("Document dependency source changed during validation")

        async def authorize(exact: TaskAgentStepRequest) -> None:
            require_source_binding()
            async with self._sessions() as current:
                await self._checks._registrations._authorize(current, exact)
            require_source_binding()

        # Only this read-only validation owns the projection. Both complete output
        # graphs still perform their own current metadata/policy/link/IAM checks.
        if parent.approval is not None or (needs_outputs and not shared_outputs):
            # Keep approved and independently sourced dependencies on the full path.
            native = await self._pending_native(
                session,
                request,
                CapabilityAttemptAdmission(
                    doc.registration_id, doc.attempt_id, attempt.number, True
                ),
                doc.actor_principal_id,
            )
            if native != doc.native_attempt:
                raise IdempotencyConflict("Document dispatch native identity changed before HTTP")
            checked = await self._check(request)
        else:
            async with reader.bracketed_read(parent, authorize) as source:
                require_source_binding()
                native = await self._pending_native(
                    session,
                    request,
                    CapabilityAttemptAdmission(
                        doc.registration_id, doc.attempt_id, attempt.number, True
                    ),
                    doc.actor_principal_id,
                    _source=source.read,
                )
                if native != doc.native_attempt:
                    raise IdempotencyConflict(
                        "Document dispatch native identity changed before HTTP"
                    )
                states: list[_Read] = []
                require_source_binding()
                checked = await self._check(request, _source=source.read, _states=states)
                require_source_binding()

                async def refresh() -> None:
                    # Final source storage reads can suspend. Recheck both existing
                    # graphs' metadata/link/policy/IAM fences after that I/O as well.
                    if states:
                        if (
                            outputs is None
                            or self._checks._outputs is not outputs
                            or outputs._registrations._source is not reader
                        ):
                            raise InvalidMutation(
                                "Document output source changed during validation"
                            )
                        await outputs.recheck_read_states(states)
                    # Those metadata reads can suspend too. Retain the exact pending
                    # native attempt/parent admission before the final resource reads.
                    latest_native = await self._pending_native(
                        session,
                        request,
                        CapabilityAttemptAdmission(
                            doc.registration_id, doc.attempt_id, attempt.number, True
                        ),
                        doc.actor_principal_id,
                        _source=source.read,
                    )
                    if latest_native != doc.native_attempt:
                        raise IdempotencyConflict(
                            "Document native attempt changed during source proof"
                        )
                    refreshed = await self._checks._current(
                        session, parent, checked.parent.parameters
                    )
                    if refreshed != checked.parent:
                        raise InvalidMutation(
                            "Document permissions changed during complete source proof"
                        )
                    final = await self._check_enrollment(checked.call, refreshed)
                    if final != checked:
                        raise InvalidMutation(
                            "Document enrollment changed during complete source proof"
                        )
                    if self._checks._registrations._source is not reader:
                        raise InvalidMutation("Document source reader changed during final refresh")
                    if self._checks._outputs is not outputs or (
                        states and (outputs is None or outputs._registrations._source is not reader)
                    ):
                        raise InvalidMutation("Document output reader changed during final refresh")

                await source.finish(refresh)
        if dispatch.subject != checked.call.subject or (
            doc.operation_id,
            doc.request_checksum,
            doc.capability,
            doc.parameters,
            doc.environment,
            doc.connector,
            doc.target,
            doc.release_checksum,
            doc.parameter_checksum,
            doc.implementation_digest,
            doc.output_schema_checksum,
            doc.actor_principal_id,
            doc.timeout_seconds,
        ) != (
            operation_id,
            digest,
            checked.call.capability,
            checked.call.parameters,
            checked.call.environment,
            checked.connector,
            checked.target,
            checked.call.release_checksum,
            checked.call.parameter_checksum,
            self._binding.implementation_digest,
            self._binding.output_schema_checksum,
            checked.call.context.principal_id,
            checked.call.timeout_seconds,
        ):
            raise IdempotencyConflict(
                "Document dispatch differs from its exact current source or target"
            )
        return checked.call.context
