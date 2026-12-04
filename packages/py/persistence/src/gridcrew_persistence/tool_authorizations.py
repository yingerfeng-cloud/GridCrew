"""Single-use document send admission: private original IAM bytes and scoped Evidence."""

import asyncio
import hashlib
from dataclasses import dataclass, fields
from datetime import UTC, datetime
from typing import Literal, overload
from uuid import UUID, uuid5

from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSubject,
    IdempotencyConflict,
    InvalidMutation,
    MutationMetadata,
    ResourceAttributes,
    ResourceScope,
)
from gridcrew_application.assembly import asset_reference_from_contract
from gridcrew_application.authorization_capture import (
    AuthorizationCapture,
    authorization_evaluator_checksum,
)
from gridcrew_application.historical_tool_authorization import (
    original_document_tool_authorization_violations,
)
from gridcrew_application.policy import Action
from gridcrew_application.registry_resolution import ResolvedDependency
from gridcrew_application.task_document_tools import DocumentToolDispatch
from gridcrew_contracts.assembly import AssetVersionContract, DependencyContract
from gridcrew_contracts.connector_environments import StoredConnectorEnvironmentSnapshot
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot
from gridcrew_contracts.model_authorizations import ModelAuthorizationEnvelope
from gridcrew_contracts.runtime_policies import RuntimePolicySnapshot
from gridcrew_contracts.tool_authorizations import (
    TOOL_AUTHORIZATION_KIND,
    CapturedToolResource,
    DocumentToolAuthorizationDocument,
    DocumentToolEnvelope,
    DocumentToolIAMV2,
    ToolAuthorizationEnvelope,
    ToolAuthorizationEnvelopeV2,
    decode_document_tool_envelope,
    document_tool_iam,
    encode_document_tool_envelope,
    pack_document_tool_iam,
    tool_authorization_identity,
    tool_authorization_key,
)
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import AssetKind, DependencyDescriptor, payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.capability_call_checks import SqlCapabilityCallChecks
from gridcrew_persistence.change_log import append_change
from gridcrew_persistence.model_observation_documents import ModelSourceBlobs
from gridcrew_persistence.model_observations import ObservationBlobs
from gridcrew_persistence.models import EmployeeRelease, Evidence, Task
from gridcrew_persistence.pending_tool_checks import tool_request_identity
from gridcrew_persistence.selected_permissions import require_current_actions

KIND = TOOL_AUTHORIZATION_KIND
SOURCE = "gridcrew.tool-gateway.authorization.v1"
__all__ = [
    "KIND",
    "SOURCE",
    "SqlDocumentToolSendAuthorizations",
    "document_tool_authorization_capture",
    "read_tool_authorization_bytes",
    "tool_authorization_capture_envelope",
    "tool_authorization_identity",
    "tool_authorization_key",
]


def _explicit_byte_limit(value: object, choices: tuple[int, int]) -> bool:
    return type(value) is int and value in choices


def tool_authorization_capture_envelope(
    capture: AuthorizationCapture,
    *,
    max_bytes: Literal[524288, 1048576] = 524288,
) -> ModelAuthorizationEnvelope:
    """Keep every actual Tool check within its dedicated bound; model limits are unchanged."""
    try:
        if not _explicit_byte_limit(max_bytes, (524288, 1048576)):
            raise ValueError
        if capture.unavailable:
            raise ValueError
        result = ModelAuthorizationEnvelope(
            evaluator_checksum=authorization_evaluator_checksum(),
            snapshots=dict(capture.snapshots),
            checks=tuple(capture.checks),
        )
        if len(result.model_dump_json().encode()) > max_bytes:
            raise ValueError
        return result
    except ValueError:
        raise InvalidMutation(
            "Original Tool authorization capture is absent or exceeds its bound"
        ) from None


def document_tool_authorization_capture(
    capture: AuthorizationCapture,
) -> ModelAuthorizationEnvelope | DocumentToolIAMV2:
    """Document-only representation repair; retain every captured logical position."""
    try:
        if capture.unavailable:
            raise ValueError
        logical = ModelAuthorizationEnvelope(
            evaluator_checksum=authorization_evaluator_checksum(),
            snapshots=dict(capture.snapshots),
            checks=tuple(capture.checks),
        )
        return pack_document_tool_iam(logical)
    except ValueError:
        raise InvalidMutation("Original Document Tool authorization exceeds its bound") from None


async def read_tool_authorization_bytes(
    blobs: ModelSourceBlobs,
    key: str,
    checksum: str,
    size: int,
    *,
    max_bytes: Literal[1048576, 2097152] = 1048576,
) -> bytes:
    if not _explicit_byte_limit(max_bytes, (1048576, 2097152)):
        raise InvalidMutation("Unsupported Tool authorization byte limit")
    metadata = await asyncio.to_thread(blobs.head, key)
    if not 1 <= size <= max_bytes or (
        metadata.size_bytes,
        metadata.checksum,
        metadata.media_type,
    ) != (size, checksum, "application/octet-stream"):
        raise InvalidMutation("Stored Tool authorization metadata differs")
    raw = await asyncio.to_thread(blobs.get_bytes_bounded, key, max_bytes)
    if len(raw) != size or hashlib.sha256(raw).hexdigest() != checksum:
        raise InvalidMutation("Stored Tool authorization bytes differ")
    return raw


@dataclass(frozen=True, slots=True)
class DocumentAuthorizationSources:
    release: AssembledReleaseSnapshot
    data_scope_policy: RuntimePolicySnapshot
    environment: StoredConnectorEnvironmentSnapshot
    task_owner_principal_id: UUID | None
    requester_principal_id: UUID
    workspace_status: str
    release_status: str
    data_scope_policy_owner_principal_id: UUID | None
    data_scope_policy_status: str
    resources: tuple[CapturedToolResource, ...]

    @overload
    def envelope(self, iam: ModelAuthorizationEnvelope) -> ToolAuthorizationEnvelope: ...

    @overload
    def envelope(self, iam: DocumentToolIAMV2) -> ToolAuthorizationEnvelopeV2: ...

    def envelope(self, iam: ModelAuthorizationEnvelope | DocumentToolIAMV2) -> DocumentToolEnvelope:
        contract = (
            ToolAuthorizationEnvelopeV2
            if isinstance(iam, DocumentToolIAMV2)
            else ToolAuthorizationEnvelope
        )
        return contract.model_validate(
            {
                "iam": iam,
                **{field.name: getattr(self, field.name) for field in fields(self)},
            }
        )


class SqlDocumentToolSendAuthorizations:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        authorization: AuthorizationService,
        collector: AuthorizationSubject,
        blobs: ObservationBlobs,
        *,
        environment: str,
    ) -> None:
        if environment not in {"local", "test", "development", "staging", "production"}:
            raise ValueError("Explicit Tool authorization storage environment is required")
        if (
            collector.actor_type is not ActorType.SERVICE
            or collector.authentication_method is not AuthenticationMethod.TRUSTED_SYSTEM
        ):
            raise ValueError("Tool authorization requires a trusted independent collector")
        self._sessions, self._authorization, self._collector = sessions, authorization, collector
        self._blobs, self._environment = blobs, environment

    async def require_unused(self, session: AsyncSession, dispatch: DocumentToolDispatch) -> None:
        identity = tool_authorization_identity(uuid5(dispatch.document.attempt_id, "dispatch"))
        if await session.get(Evidence, identity) is not None:
            raise IdempotencyConflict("Document send authorization has already been consumed")

    async def collector_context(
        self, session: AsyncSession, dispatch: DocumentToolDispatch
    ) -> tuple[ActorContext, Task]:
        parent, _, _ = tool_request_identity(dispatch.request)
        c, subject = parent.decision.inputs.context, self._collector
        if subject.tenant_id != c.scope.tenant_id or subject.principal_id == c.actor_principal_id:
            raise AuthorizationDenied("Tool authorization needs an independent scoped collector")
        task = await session.scalar(
            select(Task)
            .where(Task.tenant_id == subject.tenant_id, Task.id == c.owner_id)
            .execution_options(populate_existing=True)
        )
        if task is None or (task.organization_id, task.workspace_id, task.employee_release_id) != (
            c.scope.organization_id,
            c.scope.workspace_id,
            c.release.object_id,
        ):
            raise InvalidMutation("Tool authorization Task differs from its original scope")
        scope = ResourceScope(task.tenant_id, task.organization_id, task.workspace_id)
        identity = tool_authorization_identity(uuid5(dispatch.document.attempt_id, "dispatch"))
        context = await require_current_actions(
            self._authorization,
            subject,
            (
                (
                    AuthorizationRequest(
                        Action.EXECUTION_READ.value, "workflow_execution", task.id, scope
                    ),
                    ResourceAttributes(task.owner_principal_id),
                ),
                (
                    AuthorizationRequest(Action.EVIDENCE_CREATE.value, "evidence", None, scope),
                    ResourceAttributes(subject.principal_id),
                ),
                (
                    AuthorizationRequest(Action.EVIDENCE_READ.value, "evidence", identity, scope),
                    ResourceAttributes(subject.principal_id, "active"),
                ),
            ),
        )
        if (
            context.tenant_id,
            context.principal_id,
            context.actor_type,
            context.authentication_method,
        ) != (
            subject.tenant_id,
            subject.principal_id,
            subject.actor_type,
            subject.authentication_method,
        ):
            raise AuthorizationDenied("Tool collector authority differs from its actual identity")
        return context, task

    async def sources(
        self, session: AsyncSession, dispatch: DocumentToolDispatch, checks: SqlCapabilityCallChecks
    ) -> DocumentAuthorizationSources:
        """Load actual source facts, never infer required resources from captured checks."""
        parent, _, _ = tool_request_identity(dispatch.request)
        c, subject, doc = parent.decision.inputs.context, dispatch.subject, dispatch.document
        task = await session.scalar(
            select(Task)
            .where(Task.tenant_id == c.scope.tenant_id, Task.id == c.owner_id)
            .execution_options(populate_existing=True)
        )
        release = await session.scalar(
            select(EmployeeRelease)
            .where(
                EmployeeRelease.tenant_id == c.scope.tenant_id,
                EmployeeRelease.id == c.release.object_id,
            )
            .execution_options(populate_existing=True)
        )
        if (
            task is None
            or release is None
            or (
                task.organization_id,
                task.workspace_id,
                task.employee_release_id,
                release.checksum,
                payload_checksum(release.snapshot),
                release.release_version,
                release.status,
                release.source_kind,
            )
            != (
                c.scope.organization_id,
                c.scope.workspace_id,
                c.release.object_id,
                c.release.checksum,
                c.release.checksum,
                c.release.version,
                "executable",
                "assembly",
            )
        ):
            raise InvalidMutation("Tool authorization sources differ from the original Task")
        snapshot = AssembledReleaseSnapshot.model_validate(release.snapshot)
        policy_ref = snapshot.content.data_scope_policy
        if policy_ref is None:
            raise InvalidMutation("Tool authorization needs its original data scope policy")
        policy_owner = await checks._policies.get_object(
            subject, AssetKind.DATA_SCOPE_POLICY, policy_ref.object_id
        )
        policy = await checks._policies.get_version(
            subject, AssetKind.DATA_SCOPE_POLICY, policy_ref.object_id, policy_ref.version
        )
        workspace = await checks._platform.get_workspace(subject, task.workspace_id)
        environment = await checks._environments.get_version(subject, doc.environment, writing=True)
        nodes = {node.descriptor.reference: node for node in snapshot.dependency_manifest.nodes}

        def descriptor(value: DependencyContract) -> DependencyDescriptor:
            return DependencyDescriptor(
                asset_reference_from_contract(value.reference),
                value.binding_id,
                value.implementation_digest,
                value.input_schema_checksum,
                value.output_schema_checksum,
            )

        # Reuse the bounded graph reader, not a previous source or IAM snapshot.
        # It checks the actual owners/scopes and live grants around version I/O.
        graph = await checks._registry.read_graph(
            subject,
            roots=(asset_reference_from_contract(parent.step.capability),),
            manifest={
                asset_reference_from_contract(ref): ResolvedDependency(
                    descriptor(node.descriptor),
                    tuple(descriptor(child) for child in node.dependencies),
                )
                for ref, node in nodes.items()
                if ref.kind in {"skill", "tool", "connector"}
            },
        )
        pending = [parent.step.capability]
        seen: set[AssetVersionContract] = set()
        resources = []
        while pending:
            ref = pending.pop()
            if ref in seen:
                continue
            if (
                len(seen) >= 128
                or ref not in nodes
                or ref.kind not in {"skill", "tool", "connector"}
            ):
                raise InvalidMutation("Tool authorization dependency closure is invalid")
            seen.add(ref)
            obj, version = graph[asset_reference_from_contract(ref)]
            if version.reference != asset_reference_from_contract(
                ref
            ) or version.descriptor().to_payload() != nodes[ref].descriptor.model_dump(mode="json"):
                raise InvalidMutation("Tool authorization capability source changed")
            resources.append(
                CapturedToolResource(
                    reference=ref, owner_principal_id=obj.owner_principal_id, status=obj.status
                )
            )
            pending.extend(dependency.reference for dependency in nodes[ref].dependencies)
        resources.append(
            CapturedToolResource(
                reference=doc.environment,
                owner_principal_id=environment.object.owner_principal_id,
                status=environment.object.status,
            )
        )
        return DocumentAuthorizationSources(
            snapshot,
            policy.snapshot,
            environment.snapshot,
            task.owner_principal_id,
            task.requester_principal_id,
            workspace.status,
            release.status,
            policy_owner.owner_principal_id,
            policy_owner.status,
            tuple(sorted(resources, key=lambda resource: resource.reference.model_dump_json())),
        )

    async def prepare(
        self, dispatch: DocumentToolDispatch, envelope: DocumentToolEnvelope
    ) -> DocumentToolAuthorizationDocument:
        async with self._sessions() as session:
            await self.require_unused(session, dispatch)
            await self.collector_context(session, dispatch)
        if (
            original_document_tool_authorization_violations(
                envelope, dispatch.document, dispatch.request
            )
            != ()
        ):
            raise InvalidMutation("Document send needs complete allowed original authorization")
        raw = encode_document_tool_envelope(envelope)
        try:
            decode_document_tool_envelope(raw)
        except ValueError:
            raise InvalidMutation("Tool authorization exceeds its private shape limit") from None
        doc = self._document(dispatch, envelope, raw)
        doc = doc.model_copy(update={"object_key": tool_authorization_key(self._environment, doc)})
        await asyncio.to_thread(
            self._blobs.put_bytes,
            doc.object_key,
            raw,
            media_type="application/octet-stream",
            checksum=doc.body_checksum,
        )
        await read_tool_authorization_bytes(
            self._blobs, doc.object_key, doc.body_checksum, doc.body_bytes
        )
        async with self._sessions() as session:
            await self.collector_context(session, dispatch)
        return doc

    async def commit(
        self,
        session: AsyncSession,
        dispatch: DocumentToolDispatch,
        prepared: DocumentToolAuthorizationDocument,
        collector: ActorContext,
        task: Task,
    ) -> None:
        await self.require_unused(session, dispatch)
        doc = prepared.model_copy(update={"confirmed_at": datetime.now(UTC)})
        parent, _, _ = tool_request_identity(dispatch.request)
        if doc.confirmed_at >= parent.execution_deadline:
            raise InvalidMutation("Document send expired before authorization commit")
        identity = tool_authorization_identity(doc.dispatch_id)
        checksum = payload_checksum(doc.model_dump(mode="json"))
        session.add(
            Evidence(
                id=identity,
                tenant_id=doc.tenant_id,
                organization_id=task.organization_id,
                workspace_id=task.workspace_id,
                source_kind=KIND,
                source=SOURCE,
                request_id=str(identity),
                service_or_model_version=dispatch.document.binding_id,
                data_time=doc.confirmed_at,
                checksum=checksum,
                verification_status="verified",
                verification_details=doc.model_dump(mode="json"),
                schema_version=1,
                actor_id=collector.principal_id,
                correlation_id=collector.correlation_id,
                trace_id=collector.trace_id,
            )
        )
        await append_change(
            session,
            context=collector,
            metadata=MutationMetadata(
                action="tool_call:authorization_captured",
                idempotency_key=f"tool-authorization:{identity}",
                request_digest=checksum,
                policy_versions=collector.policy_versions,
            ),
            object_type="evidence",
            object_id=identity,
            object_version=1,
            before=None,
            organization_id=task.organization_id,
            workspace_id=task.workspace_id,
            result={"id": str(identity), "dispatch_id": str(doc.dispatch_id)},
        )

    def _document(
        self, dispatch: DocumentToolDispatch, envelope: DocumentToolEnvelope, raw: bytes
    ) -> DocumentToolAuthorizationDocument:
        parent, _, request_checksum = tool_request_identity(dispatch.request)
        context, original = parent.decision.inputs.context, dispatch.document
        return DocumentToolAuthorizationDocument(
            tenant_id=context.scope.tenant_id,
            organization_id=context.scope.organization_id,
            workspace_id=context.scope.workspace_id,
            task_id=context.owner_id,
            dispatch_id=uuid5(original.attempt_id, "dispatch"),
            dispatch_checksum=payload_checksum(original.model_dump(mode="json")),
            request_checksum=request_checksum,
            attempt_id=original.attempt_id,
            actor_principal_id=original.actor_principal_id,
            confirmed_at=datetime.now(UTC),
            evaluator_checksum=envelope.iam.evaluator_checksum,
            check_count=len(document_tool_iam(envelope).checks),
            object_key="pending",
            body_checksum=hashlib.sha256(raw).hexdigest(),
            body_bytes=len(raw),
        )
